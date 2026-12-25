"""P2-10: навигация пользователя и страница ошибки.

Проверяется: «🛒 Покупки» в основной навигации есть только при активном плане
или черновике (URL `/shopping?id=…` / `/shopping?week=…`); на странице ошибки
одна основная кнопка «На главную» (`/start`), «Рецепты» — вторичная, без
`javascript:` и без ссылки «Каталог»; админ-навигации и переключателя режимов
нет, ссылки импорта и «Моих рецептов» в шапке отсутствуют.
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
        id=recipe_id,
        title=f"{meal}-{recipe_id}",
        meal=meal,
        kcal_per_portion=kcal,
        ingredients=[RecipeIngredient(
            ingredient_id=ingredient_id, quantity=Decimal("200"), unit="g",
        )],
        tools=("stove", "pot"),
    )


def _seed_catalog(client: TestClient) -> None:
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


def _plan_id(client: TestClient) -> int:
    response = post(client, "/start", {**_two_members(), "duration_days": "7"})
    assert response.status_code == 303, response.text
    return int(parse_qs(urlsplit(response.headers["location"]).query)["id"][0])


def _main_nav(html: str) -> str:
    return html.split('aria-label="Основная навигация"', 1)[1].split("</nav>", 1)[0]


def test_main_nav_shows_shopping_link_for_active_plan(client: TestClient) -> None:
    """При активном плане в шапке есть «🛒 Покупки» с id плана."""
    _seed_catalog(client)
    plan_id = _plan_id(client)

    for path in (f"/plan?id={plan_id}", f"/menu?id={plan_id}"):
        response = client.get(path)
        assert response.status_code == 200, response.text
        nav = _main_nav(response.text)
        assert f'href="/shopping?id={plan_id}">🛒 Покупки' in nav, (path, nav)


def test_main_nav_shows_shopping_link_for_draft(client: TestClient) -> None:
    """У черновика в шапке «🛒 Покупки» ведёт на /shopping?id=черновика."""
    _seed_catalog(client)
    plan_id = _plan_id(client)
    with session_scope(factory(client)) as session:
        service = PlannerService(session)
        draft_id = service.save_draft(service.get_document(plan_id))
    response = client.get(f"/preview?id={draft_id}")
    assert response.status_code == 200, response.text
    nav = _main_nav(response.text)
    assert f'href="/shopping?id={draft_id}">🛒 Покупки' in nav


def test_main_nav_hides_shopping_link_without_plan(client: TestClient) -> None:
    """Без плана и черновика пункта «Покупки» в шапке нет."""
    response = client.get("/start")
    assert response.status_code == 200
    nav = _main_nav(response.text)
    assert "/shopping" not in nav
    assert "Покупки" not in nav


def test_main_nav_shopping_uses_week_when_only_active_plan_of_period(client: TestClient) -> None:
    """На странице периода `/?week=…` с принятым планом ссылка идёт через `week`."""
    _seed_catalog(client)
    plan_id = _plan_id(client)
    with session_scope(factory(client)) as session:
        week = PlannerService(session).get_document(plan_id).request_snapshot.week_key
    response = client.get(f"/?week={week}")
    assert response.status_code == 200, response.text
    nav = _main_nav(response.text)
    assert f'href="/shopping?week={week}">🛒 Покупки' in nav


def test_error_page_has_single_primary_home_button_and_no_javascript(client: TestClient) -> None:
    """error.html: «На главную» — основная кнопка, «Рецепты» — вторичная, без JS."""
    response = client.get("/unknown-route", follow_redirects=False)
    assert response.status_code == 404
    body = response.text
    assert "javascript:" not in body
    actions = body.split('<div class="actions">', 1)[1].split("</div>", 1)[0]
    assert re.search(r'<a class="btn" href="/start">На главную</a>', actions)
    assert re.search(r'<a class="btn secondary" href="/recipes">Рецепты</a>', actions)
    # Основная кнопка в блоке действий одна.
    assert actions.count('class="btn"') == 1
    assert 'href="/catalog"' not in body


def test_no_admin_nav_or_mode_switch_in_user_pages(client: TestClient) -> None:
    """В обычных страницах нет админ-навигации, переключателя режимов и админ-ссылок."""
    for path in ("/start", "/"):
        response = client.get(path)
        assert response.status_code == 200
        body = response.text
        assert 'aria-label="Администрирование"' not in body
        assert 'class="mode-switch"' not in body
        assert "data-mode=" not in body and "data-mode-choice" not in body
        assert "admin-only" not in body and "user-only" not in body
        assert 'href="/catalog"' not in body
        assert 'href="/recipes/import"' not in body
        assert 'href="/my-recipes"' not in body
        assert 'href="/stores"' not in body
        assert 'href="/prices"' not in body
        nav = _main_nav(body)
        for href in ("/survey", "/candidates"):
            assert f'href="{href}' not in nav


def test_legacy_admin_cookie_does_not_enable_admin_ui(client: TestClient) -> None:
    """Cookie `mp_mode=admin` больше не включает админ-навигацию и ссылку на каталог в ошибке."""
    client.cookies.set("mp_mode", "admin")
    try:
        body = client.get("/start").text
        error = client.get("/unknown-route", follow_redirects=False).text
    finally:
        client.cookies.delete("mp_mode")
    assert 'aria-label="Администрирование"' not in body
    assert "data-mode=" not in body
    assert 'href="/catalog"' not in error
    assert 'href="/catalog"' not in body
    assert 'href="/recipes/import"' not in body
    assert 'href="/my-recipes"' not in body
