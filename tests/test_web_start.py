"""Офлайн-проверки простого потока меню: `/start` → `/menu` (спека 2026-12-07)."""
from __future__ import annotations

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
from app.services.contracts import (
    Recipe,
    RecipeIngredient,
    Tool,
)
from app.services.planner.service import PlannerService
from app.services.recipes.service import CatalogService
from app.web.routes import pages
from tests.factories import make_ingredient, make_recipe

Fields = dict[str, str | list[str]]
# Калорийность приёмов: 3 × 300 + вместимость порции до 3 даёт цели 2000/2600.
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


def seed_catalog(client: TestClient) -> None:
    """24 approved-рецепта (8 на приём) с собственными ингредиентами и техникой."""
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


def _two_members() -> Fields:
    return {
        "member_id": ["", ""],
        "member_label": ["Даша", "Саша"],
        "member_kcal": ["2000", "2600"],
    }


def menu_id(response: Any) -> int:
    assert response.status_code == 303, response.text
    assert response.headers["location"].startswith("/menu?id=")
    return int(parse_qs(urlsplit(response.headers["location"]).query)["id"][0])


def test_root_redirects_to_start(client: TestClient) -> None:
    response = client.get("/", follow_redirects=False)
    assert response.status_code == 303
    assert response.headers["location"] == "/start"


def test_start_page_shows_members_exclusions_and_durations(client: TestClient) -> None:
    response = client.get("/start")
    assert response.status_code == 200
    text = response.text
    assert 'name="member_label"' in text
    assert 'name="member_kcal"' in text
    assert "7 дней" in text
    assert "31 день" in text
    # По умолчанию выбран период 7 дней.
    assert 'value="7"' in text and "checked" in text


def test_start_has_snacks_selector(client: TestClient) -> None:
    response = client.get("/start")
    assert response.status_code == 200
    assert 'name="snacks_per_day"' in response.text
    assert "Перекусов в день" in response.text


def test_start_saves_snacks_and_menu_and_pdf_show_them(client: TestClient) -> None:
    import pymupdf

    seed_catalog(client)
    response = post(client, "/start", {
        **_two_members(), "duration_days": "7", "snacks_per_day": "1",
    })
    plan_id = menu_id(response)
    with session_scope(factory(client)) as session:
        plan = PlannerService(session).get_document(plan_id)
    assert plan.request_snapshot.snacks_per_day == 1
    assert plan.request_snapshot.slot_count == 28
    assert any(entry.meal == "perekus" for entry in plan.entries)

    page = client.get(f"/menu?id={plan_id}")
    assert page.status_code == 200
    assert "Перекус 1" in page.text
    assert 'data-meal-index="0"' in page.text
    assert 'data-slot-count="28"' in page.text

    plan_page = client.get(f"/plan?id={plan_id}")
    assert plan_page.status_code == 200
    assert "Перекус 1" in plan_page.text
    assert 'name="meal_index"' in plan_page.text
    assert 'data-meal-index-field hidden' in plan_page.text

    candidates_page = client.get(f"/candidates?week={plan.request_snapshot.week_key}")
    assert candidates_page.status_code == 200
    assert "Перекус (пул)" in candidates_page.text
    assert "перекусы" in candidates_page.text

    pdf = client.get(f"/pdf?id={plan_id}")
    assert pdf.status_code == 200
    document = pymupdf.open(stream=pdf.content, filetype="pdf")
    text = "".join(page.get_text() for page in document)
    assert "Перекус 1" in text


def test_start_rejects_bad_snacks_count(client: TestClient) -> None:
    response = post(client, "/start", {
        **_two_members(), "duration_days": "7", "snacks_per_day": "4",
    })
    assert response.status_code == 400
    assert "от 0 до 3" in response.text


def test_start_generates_two_people_and_redirects_to_menu(client: TestClient) -> None:
    seed_catalog(client)
    response = post(client, "/start", {**_two_members(), "duration_days": "7"})
    plan_id = menu_id(response)

    page = client.get(f"/menu?id={plan_id}")
    assert page.status_code == 200
    text = page.text
    assert "Даша" in text and "Саша" in text
    assert f"/pdf?id={plan_id}" in text
    assert f"/shopping?id={plan_id}" in text
    assert f"/shopping/pdf?id={plan_id}" in text
    assert "Меню на 7 дней" in text


def test_start_exclusion_is_respected(client: TestClient) -> None:
    seed_catalog(client)
    response = post(client, "/start", {
        **_two_members(), "duration_days": "7", "excluded_ingredient_ids": "1",
    })
    plan_id = menu_id(response)
    with session_scope(factory(client)) as session:
        plan = PlannerService(session).get_document(plan_id)
        used = {item.ingredient_id for entry in plan.entries for item in entry.ingredients}
    assert 1 not in used


@pytest.mark.parametrize(
    ("data", "message"),
    [
        ({"member_id": [""], "member_label": [""], "member_kcal": [""]},
         "Укажите имя и калорийность"),
        ({"member_id": [""], "member_label": ["Даша"], "member_kcal": ["0"]}, "больше нуля"),
    ],
)
def test_start_rejects_bad_members(client: TestClient, data: Fields, message: str) -> None:
    response = post(client, "/start", {**data, "duration_days": "7"})
    assert response.status_code == 400
    assert message in response.text
