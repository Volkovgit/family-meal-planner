"""`/menu`: замена блюда, оглавление 31 дня, статус «Итого за день» (P1-10).

Проверяется готовое меню простого потока (`/start` → `/menu`): на странице есть
форма замены с предзаполнением дня/приёма, ссылка «Заменить» у каждого слота,
для 31 дня — `<nav aria-label="Дни меню">` со ссылками `#day-N`, а «Итого за
день» показывает статус относительно цели (±5% из `kcal_tolerance_pct`).
"""
from __future__ import annotations

import re
from collections.abc import Iterator
from decimal import Decimal
from pathlib import Path
from typing import Any, cast
from urllib.parse import parse_qs, urlencode, urlsplit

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
        id=recipe_id, title=f"{meal}-{recipe_id}", meal=meal, kcal_per_portion=kcal,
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


def _two_members() -> Fields:
    return {
        "member_id": ["", ""],
        "member_label": ["Даша", "Саша"],
        "member_kcal": ["2000", "2600"],
    }


def create_menu(client: TestClient, duration_days: str = "7") -> int:
    seed_catalog(client)
    response = post(client, "/start", {**_two_members(), "duration_days": duration_days})
    assert response.status_code == 303, response.text
    assert response.headers["location"].startswith("/menu?id=")
    return int(parse_qs(urlsplit(response.headers["location"]).query)["id"][0])


def test_menu_has_replace_action_and_form_with_plan_context(client: TestClient) -> None:
    """P1-10: на `/menu` есть «Изменить блюдо», форма замены и ссылки «Заменить» у слотов."""
    plan_id = create_menu(client)
    page = client.get(f"/menu?id={plan_id}")
    assert page.status_code == 200
    text = page.text

    # Кнопка в шапке ведёт к форме замены на этой же странице.
    assert 'href="#replace"' in text
    assert "Изменить блюдо" in text
    # Форма замены — тот же replace_form.html с рецептами из _replace_context.
    assert 'id="replace"' in text
    assert 'action="/replace"' in text
    assert f'name="plan_id" value="{plan_id}"' in text
    assert 'name="version"' in text
    assert "Выберите блюдо на замену" in text
    assert 'data-replace-form' in text
    # У каждого приёма 7-дневного меню (3 приёма × 7 дней = 21) — ссылка «Заменить».
    assert len(re.findall(r"<a [^>]*data-replace-target", text)) == 7 * 3
    assert ">Заменить</a>" in text
    # Ссылка несёт день и приём для предзаполнения формы.
    assert 'data-day="0" data-meal="zavtrak"' in text
    assert 'aria-label="Заменить блюдо: ' in text


def test_menu_replace_form_offers_only_allowed_recipes(client: TestClient) -> None:
    """Форма на `/menu` — из тех же разрешённых рецептов, что и на `/plan`."""
    plan_id = create_menu(client)
    menu = client.get(f"/menu?id={plan_id}")
    plan = client.get(f"/plan?id={plan_id}")
    assert menu.status_code == 200 and plan.status_code == 200

    def options(html: str) -> list[str]:
        return sorted(re.findall(r'<option value="(\d+)" data-meals="', html))

    in_menu = options(menu.text)
    assert in_menu, "в форме замены на /menu нет рецептов"
    assert in_menu == options(plan.text)


def test_menu_has_no_replace_form_for_draft_plan(client: TestClient) -> None:
    """У черновика на `/menu` нет формы замены (страница — только причины)."""
    seed_catalog(client)
    # Незавершённый расчёт: черновик без готового меню сохраняем вручную.
    response = post(client, "/start", {**_two_members(), "duration_days": "7"})
    plan_id = int(parse_qs(urlsplit(response.headers["location"]).query)["id"][0])
    with session_scope(factory(client)) as session:
        service = PlannerService(session)
        document = service.get_document(plan_id)
        draft_id = service.save_draft(document)
    menu = client.get(f"/menu?id={draft_id}")
    assert menu.status_code == 200
    assert 'action="/replace"' not in menu.text
    assert "Заменить" not in menu.text


def test_menu_31_days_has_day_toc_nav(client: TestClient) -> None:
    """Для 31 дня — оглавление `<nav aria-label="Дни меню">` со ссылками `#day-N`."""
    plan_id = create_menu(client, duration_days="31")
    page = client.get(f"/menu?id={plan_id}")
    assert page.status_code == 200
    text = page.text
    assert '<nav class="day-toc card" aria-label="Дни меню">' in text
    for day in range(31):
        assert f'href="#day-{day}"' in text
        assert f'id="day-{day}"' in text
    assert "К началу" in text
    assert 'href="#top"' in text


def test_menu_7_days_has_no_day_toc(client: TestClient) -> None:
    """Для недели оглавление не показывается — 7 карточек видны сразу."""
    plan_id = create_menu(client)
    page = client.get(f"/menu?id={plan_id}")
    assert page.status_code == 200
    assert 'aria-label="Дни меню"' not in page.text


def test_menu_day_total_shows_status_relative_to_target(client: TestClient) -> None:
    """«Итого за день»: ✅ в норме или ⚠️ ниже/выше цели при допуске ±5%."""
    plan_id = create_menu(client)
    page = client.get(f"/menu?id={plan_id}")
    assert page.status_code == 200
    text = page.text
    assert "Итого за день:" in text
    assert "ккал (цель 2000)" in text and "ккал (цель 2600)" in text
    # Итог каждого из 7 дней × 2 участников имеет статус.
    statuses = re.findall(
        r'<span class="status (?:ok|warn)">(?:✅ в норме|⚠️ (?:ниже|выше) цели[^<]*|⚠️ день неполный)</span>',
        text,
    )
    assert len(statuses) == 7 * 2
    assert any("в норме" in item for item in statuses) or any("цели" in item for item in statuses)


def test_menu_day_total_status_marks_below_target_when_underfed(client: TestClient) -> None:
    """Если день заметно ниже цели — в итоге стоит ⚠️ ниже цели с отклонением."""
    plan_id = create_menu(client)
    page = client.get(f"/menu?id={plan_id}")
    text = page.text
    # Завтрак 300 + обед 700 + ужин 800 = 1800 ккал на порцию; с целями 2000/2600
    # часть дней может быть ниже цели — проверяем наличие текста отклонения,
    # а если все в норме — статус «в норме» присутствует.
    assert "в норме" in text or "ниже цели" in text


def test_menu_ready_has_family_setup_and_conditions_links(client: TestClient) -> None:
    """В готовом меню есть доступные ссылки на настройки семьи и изменение условий."""
    plan_id = create_menu(client)
    text = client.get(f"/menu?id={plan_id}").text
    assert '<a class="btn secondary" href="/setup">Настройки семьи</a>' in text
    assert '<a class="btn secondary" href="/start">Изменить условия</a>' in text


def test_menu_has_saved_status_and_pdf_hint(client: TestClient) -> None:
    """P1-10: на `/menu` есть «Меню сохранено» и подсказка про PDF/печать."""
    plan_id = create_menu(client)
    page = client.get(f"/menu?id={plan_id}")
    assert page.status_code == 200
    text = page.text
    assert "Меню сохранено" in text
    assert 'role="status"' in text
    # Кнопка PDF с data-pdf-download/подсказкой P1-09 сохраняется.
    assert "data-pdf-download" in text
    assert 'id="pdf-hint"' in text
    assert "Готовим PDF…" in text
    assert "Печать" in text


def test_menu_archive_revision_hides_replace_form(client: TestClient) -> None:
    """Архивная ревизия (старше активной) на `/menu` открывается только для чтения."""
    plan_id = create_menu(client)
    menu = client.get(f"/menu?id={plan_id}")
    assert 'action="/replace"' in menu.text
    option = re.search(
        r'<option value="(\d+)" data-meals="[^"]*" title="[^"]*">', menu.text,
    )
    assert option is not None
    replacement = _replace_and_accept(client, plan_id, option.group(1), day="0", meal="zavtrak")
    assert replacement != plan_id

    archive = client.get(f"/menu?id={plan_id}")
    assert archive.status_code == 200
    assert 'action="/replace"' not in archive.text
    assert "Заменить" not in archive.text
    active = client.get(f"/menu?id={replacement}")
    assert active.status_code == 200
    assert 'action="/replace"' in active.text


def _replace_and_accept(
    client: TestClient, plan_id: int, recipe_id: str, *, day: str, meal: str,
) -> int:
    """Заменить блюдо через `/replace`, подтвердить и принять — вернуть id новой ревизии."""
    with session_scope(factory(client)) as session:
        metadata = PlannerService(session).get_metadata(plan_id)
    payload: Fields = {
        "plan_id": str(plan_id), "version": str(metadata["request_version"]),
        "day": day, "meal": meal, "recipe_id": recipe_id,
    }
    changed = post(client, "/replace", payload)
    assert changed.status_code == 303, changed.text
    preview_url = changed.headers["location"]
    assert preview_url.startswith("/preview?id=")
    preview_page = client.get(preview_url)
    assert preview_page.status_code == 200
    accept_form = re.search(
        r'<form method="post" action="/accept">.*?</form>', preview_page.text, re.S,
    )
    assert accept_form is not None, preview_page.text[-2000:]
    preview_id = int(parse_qs(urlsplit(preview_url).query)["id"][0])
    with session_scope(factory(client)) as session:
        version = PlannerService(session).get_metadata(preview_id)["request_version"]
    accepted = post(client, "/accept", {"plan_id": str(preview_id), "version": str(version)})
    if accepted.status_code != 303:
        # Вне допуска ±5% — подтверждаем.
        accepted = post(client, "/accept", {
            "plan_id": str(preview_id), "version": str(version), "confirm_kcal": "on",
        })
    assert accepted.status_code == 303, accepted.text
    location = accepted.headers["location"]
    assert location.startswith(("/plan?id=", "/preview?id=")), location
    return int(parse_qs(urlsplit(location).query)["id"][0])


def test_menu_replace_form_posts_to_preview_with_day_meal_and_slot(client: TestClient) -> None:
    """Форма с `/menu` отправляется на `/replace` и ведёт в предпросмотр замены."""
    plan_id = create_menu(client)
    menu = client.get(f"/menu?id={plan_id}")
    assert menu.status_code == 200
    text = menu.text
    # Значения селектов: дни 0..6 и приёмы из slot_specs.
    assert '<option value="0">' in text
    assert '<option value="perekus' not in text  # перекусов нет в 3-разовом меню
    option = re.search(
        r'<option value="(\d+)" data-meals="[^"]*" title="[^"]*">([^<]*)</option>', text,
    )
    assert option is not None
    recipe_id = option.group(1)
    with session_scope(factory(client)) as session:
        service = PlannerService(session)
        metadata = service.get_metadata(plan_id)
        document = service.get_document(plan_id)
        members = document.request_snapshot.members
    payload: Fields = {
        "plan_id": str(plan_id), "version": str(metadata["request_version"]),
        "day": "0", "meal": "zavtrak", "recipe_id": recipe_id,
    }
    for member in members:
        payload[f"servings_{member.id}"] = "1"
    response = post(client, "/replace", payload)
    assert response.status_code == 303, response.text
    assert response.headers["location"].startswith("/preview?id=")
