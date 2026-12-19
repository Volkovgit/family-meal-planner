"""P1-09: PDF через web — кэш, читаемые имена файлов и подсказка для 31 дня."""
from __future__ import annotations

import re
import time
from collections.abc import Iterator
from decimal import Decimal
from pathlib import Path
from typing import Any, cast
from urllib.parse import parse_qs, unquote, urlencode, urlsplit

import pymupdf
import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from sqlalchemy.orm import Session, sessionmaker

from app import main
from app.config import DEFAULTS, Settings
from app.db.session import session_scope
from app.services.contracts import Recipe, RecipeIngredient, Tool
from app.services.planner.service import PlannerService
from app.services.recipes.service import CatalogService
from app.web.routes import pages
from tests.factories import make_ingredient, make_recipe

Fields = dict[str, str | list[str]]
_MEAL_KCAL = {"zavtrak": "300", "obed": "700", "uzhin": "800"}
_RECIPES_PER_MEAL = 8


@pytest.fixture()
def client(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Iterator[TestClient]:
    values = dict(DEFAULTS)
    for key in ("db_path", "backup_dir", "log_dir", "out_dir", "raw_dir", "imports_dir", "seed_dir",
                "source_checks_dir"):
        values[key] = str(tmp_path / ("web.db" if key == "db_path" else key))
    settings = Settings(values=values)
    monkeypatch.setattr(main, "load_settings", lambda: settings)
    monkeypatch.setattr(pages, "load_settings", lambda: settings)
    monkeypatch.setattr(main, "setup_native_libs", lambda settings: None)
    with TestClient(main.app, base_url="http://127.0.0.1", client=("127.0.0.1", 50000)) as http:
        assert http.get("/start").status_code == 200
        yield http


def factory(client: TestClient) -> sessionmaker[Session]:
    return cast(sessionmaker[Session], cast(FastAPI, client.app).state.session_factory)


def post(client: TestClient, path: str, data: Fields) -> Any:
    values: Fields = {"csrf_token": client.cookies.get("mp_csrf", ""), **data}
    return client.post(path, content=urlencode(values, doseq=True),
                       headers={"Content-Type": "application/x-www-form-urlencoded"},
                       follow_redirects=False)


def _recipe(recipe_id: int, meal: str, kcal: str, ingredient_id: int) -> Recipe:
    return make_recipe(
        id=recipe_id,
        title=f"{meal}-{recipe_id}",
        meal=meal,
        kcal_per_portion=kcal,
        ingredients=[RecipeIngredient(
            ingredient_id=ingredient_id, quantity=Decimal("200"), unit="g",
        )],
        tools=("stove", "pot"),
    )


def seed_catalog(client: TestClient) -> None:
    with session_scope(factory(client)) as session:
        catalog = CatalogService(session)
        for tool_id in ("stove", "pot", "oven"):
            catalog.add_tool(Tool(id=tool_id, name=tool_id, kind="appliance"))
        recipe_id = 1
        for meal, kcal in _MEAL_KCAL.items():
            for _ in range(_RECIPES_PER_MEAL):
                ingredient = make_ingredient(
                    id=recipe_id, name=f"Продукт {recipe_id}", composition_reviewed=True,
                )
                catalog.add_ingredient(ingredient)
                catalog.add_recipe(_recipe(recipe_id, meal, kcal, ingredient.id))
                recipe_id += 1


def two_members() -> Fields:
    return {
        "member_id": ["", ""],
        "member_label": ["Даша", "Саша"],
        "member_kcal": ["2000", "2600"],
    }


def create_menu(client: TestClient, duration_days: str = "7") -> int:
    seed_catalog(client)
    response = post(client, "/start", {
        **two_members(), "duration_days": duration_days,
    })
    assert response.status_code == 303, response.text
    assert response.headers["location"].startswith("/menu?id=")
    return int(parse_qs(urlsplit(response.headers["location"]).query)["id"][0])


def _cache_files(client: TestClient, pattern: str) -> list[Path]:
    settings = pages.load_settings()
    out_dir = settings.path("out_dir")
    return sorted(path for path in out_dir.glob(pattern) if path.is_file())


def _disposition(response: Any) -> str:
    return cast(str, response.headers["content-disposition"])


def _pdf_text(content: bytes) -> str:
    with pymupdf.open(stream=content, filetype="pdf") as document:  # type: ignore[no-untyped-call]
        return re.sub(r"\s+", " ", " ".join(page.get_text() for page in document)).strip()


def test_pdf_route_caches_second_request(client: TestClient) -> None:
    """Повторный GET /pdf не перегенерирует файл и отдаёт тот же PDF (P1-09)."""
    plan_id = create_menu(client)
    first = client.get(f"/pdf?id={plan_id}")
    assert first.status_code == 200, first.text
    assert first.headers["content-type"] == "application/pdf"
    assert first.content.startswith(b"%PDF-")
    files = _cache_files(client, "week-*-r*-*.pdf")
    assert len(files) == 1
    cached = files[0]
    first_mtime = cached.stat().st_mtime_ns
    time.sleep(0.01)

    second = client.get(f"/pdf?id={plan_id}")
    assert second.status_code == 200
    assert second.headers["content-type"] == "application/pdf"
    assert cached.stat().st_mtime_ns == first_mtime  # файл не перезаписан
    assert len(_cache_files(client, "week-*-r*-*.pdf")) == 1


def test_pdf_route_content_disposition_has_readable_russian_name(client: TestClient) -> None:
    """Content-Disposition: filename* с русским именем и датой начала периода."""
    plan_id = create_menu(client)
    response = client.get(f"/pdf?id={plan_id}")
    assert response.status_code == 200
    disposition = _disposition(response)
    assert "filename*=utf-8''" in disposition
    decoded = unquote(disposition.split("filename*=utf-8''", 1)[1])
    assert decoded.startswith("Меню на неделю ")
    assert decoded.endswith(".pdf")
    assert re.search(r"\d{2}\.\d{2}\.\d{4}", decoded)
    # Имя кэша остаётся латиницей с хэшем снимка.
    assert _cache_files(client, "week-*-r*-*.pdf")


def test_shopping_pdf_cache_uses_checks_and_readable_name(client: TestClient) -> None:
    """У списка покупок кэш учитывает отметки «куплено», имя — русское."""
    plan_id = create_menu(client)
    first = client.get(f"/shopping/pdf?id={plan_id}")
    assert first.status_code == 200, first.text
    assert first.content.startswith(b"%PDF-")
    assert "filename*=utf-8''" in _disposition(first)
    decoded = unquote(_disposition(first).split("filename*=utf-8''", 1)[1])
    assert decoded.startswith("Список покупок на неделю ")
    files = _cache_files(client, "week-*-r*-shopping-*.pdf")
    assert len(files) == 1
    first_mtime = files[0].stat().st_mtime_ns

    again = client.get(f"/shopping/pdf?id={plan_id}")
    assert again.status_code == 200
    assert files[0].stat().st_mtime_ns == first_mtime

    # Отмечаем первый продукт — кэш инвалидируется (имя с хэшем отметок другое).
    with session_scope(factory(client)) as session:
        plan = PlannerService(session).get_document(plan_id)
        assert plan.shopping_list is not None
        ingredient_id = plan.shopping_list.items[0].ingredient_id
    checked = post(client, "/shopping/check", {
        "plan_id": str(plan_id), "ingredient_id": str(ingredient_id),
        "previous": "0", "bought": "on",
    })
    assert checked.status_code == 303
    after = client.get(f"/shopping/pdf?id={plan_id}")
    assert after.status_code == 200
    files_after = _cache_files(client, "week-*-r*-shopping-*.pdf")
    assert len(files_after) == 2  # появился файл с новым хэшем отметок


def test_pdf_button_shows_hint_and_busy_state_for_31_days(client: TestClient) -> None:
    """Кнопка PDF: подсказка про 31 день, aria-busy/«Готовим PDF…» прогрессивно."""
    plan_id = create_menu(client)
    menu = client.get(f"/menu?id={plan_id}")
    assert menu.status_code == 200
    assert "Готовим PDF…" in menu.text
    assert "data-pdf-download" in menu.text
    assert "aria-busy" in menu.text
    plan = client.get(f"/plan?id={plan_id}")
    assert plan.status_code == 200
    assert "Готовим PDF…" in plan.text
    assert "data-pdf-download" in plan.text
    assert "id=\"pdf-hint\"" in plan.text


def test_menu_and_plan_link_to_compact_pdf_and_download_script(client: TestClient) -> None:
    """P1-03: на /menu и /plan есть «Компактно для печати», ссылка /pdf скачивает файл."""
    plan_id = create_menu(client)
    for path in (f"/menu?id={plan_id}", f"/plan?id={plan_id}"):
        page = client.get(path)
        assert page.status_code == 200, page.text
        assert f'href="/pdf/compact?id={plan_id}"' in page.text
        assert "Компактно для печати" in page.text
        assert f'href="/pdf?id={plan_id}"' in page.text
        assert "data-pdf-download" in page.text
        assert 'id="pdf-hint"' in page.text
        # Индикатор «Готовим PDF…» не должен оставлять кнопку занятой навсегда:
        # скачивание идёт через fetch/blob и состояние сбрасывается в then/catch.
        assert "Готовим PDF…" in page.text
        assert "createObjectURL" in page.text
        assert "60000" not in page.text

    compact = client.get(f"/pdf/compact?id={plan_id}")
    assert compact.status_code == 200, compact.text
    assert compact.headers["content-type"] == "application/pdf"
    assert compact.content.startswith(b"%PDF-")


def test_shopping_pdf_route_matches_web_labels_date_and_checkbox(client: TestClient) -> None:
    """P1-03: /shopping/pdf отдаёт PDF с веб-отделами, датой старта и квадратиком."""
    plan_id = create_menu(client)
    response = client.get(f"/shopping/pdf?id={plan_id}")
    assert response.status_code == 200, response.text
    assert response.headers["content-type"] == "application/pdf"
    assert response.content.startswith(b"%PDF-")
    text = _pdf_text(response.content)
    assert "Крупы и бакалея" in text
    assert "Молочные-яйца" not in text
    assert re.search(r"Покупки к меню с \d{2}\.\d{2}\.\d{4}", text)
    assert "Дата покупки" not in text
    assert "☐" in text


def test_pdf_button_31_day_hint_mentions_ten_seconds(client: TestClient) -> None:
    """Для 31-дневного меню кнопка предупреждает: PDF готовится дольше (~10 с)."""
    plan_id = create_menu(client, duration_days="31")
    menu = client.get(f"/menu?id={plan_id}")
    assert menu.status_code == 200
    assert "31 день" in menu.text
    assert "примерно 10 секунд" in menu.text
    plan = client.get(f"/plan?id={plan_id}")
    assert plan.status_code == 200
    assert "примерно 10 секунд" in plan.text


def test_pdf_documents_have_accessibility_structure_tree(client: TestClient) -> None:
    """PDF (меню, покупки, компактный) содержат /StructTreeRoot для скринридеров."""
    plan_id = create_menu(client)
    for path in (
        f"/pdf?id={plan_id}",
        f"/shopping/pdf?id={plan_id}",
        f"/pdf/compact?id={plan_id}",
    ):
        response = client.get(path)
        assert response.status_code == 200, (path, response.text[:200])
        with pymupdf.open(stream=response.content, filetype="pdf") as document:  # type: ignore[no-untyped-call]
            catalog = document.pdf_catalog()
            assert document.xref_get_key(catalog, "StructTreeRoot")[0] == "xref", path
            assert document.xref_get_key(catalog, "MarkInfo")[0] == "dict", path
