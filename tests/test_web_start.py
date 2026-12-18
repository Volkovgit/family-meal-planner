"""Офлайн-проверки простого потока меню: `/start` → `/menu` (спека 2026-12-07)."""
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
from app.services.contracts import (
    FamilyProfile,
    Recipe,
    RecipeIngredient,
    Tool,
)
from app.services.planner.service import PlannerService
from app.services.profile.service import ProfileService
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
    assert f"/shopping/pdf?id={plan_id}" not in text
    assert "Скачать меню" in text and "Список покупок" in text
    assert "PDF списка покупок" not in text
    assert "Составить другое меню" not in text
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
        ({"member_id": [""], "member_label": ["Даша"], "member_kcal": ["0"]},
         "Калорийность должна быть от 1 до 20000 ккал"),
    ],
)
def test_start_rejects_bad_members(client: TestClient, data: Fields, message: str) -> None:
    response = post(client, "/start", {**data, "duration_days": "7"})
    assert response.status_code == 400
    assert message in response.text


def _save_profile(client: TestClient, **updates: object) -> None:
    payload: dict[str, object] = {
        "members": [
            {"id": "d", "label": "Даша", "kcal_target": Decimal("2000")},
            {"id": "s", "label": "Саша", "kcal_target": Decimal("2600")},
        ],
        "restrictions_answered": True,
        "tools_answered": True,
        "available_tool_ids": ["stove", "pot"],
    }
    payload.update(updates)
    with session_scope(factory(client)) as session:
        ProfileService(session).save_profile(FamilyProfile.model_validate(payload))


def test_start_page_prefills_members_and_exclusions_from_profile(client: TestClient) -> None:
    seed_catalog(client)
    _save_profile(
        client,
        excluded_ingredient_ids=[1],
        allergen_exclusions=["молоко", "орехи"],
    )

    response = client.get("/start")

    assert response.status_code == 200
    text = response.text
    assert 'value="Даша"' in text and 'value="Саша"' in text
    assert 'value="2000"' in text and 'value="2600"' in text
    assert "Из настроек семьи:" in text
    assert "аллергены: молоко, орехи" in text
    assert 'name="excluded_ingredient_ids" value="1" checked' in text
    assert "объединяются с выбранными здесь" in text


def test_start_post_combines_profile_restrictions_and_form_allergens(client: TestClient) -> None:
    seed_catalog(client)
    _save_profile(client, excluded_ingredient_ids=[1], allergen_exclusions=["лактоза"])

    response = post(client, "/start", {
        **_two_members(), "duration_days": "7",
        "excluded_ingredient_ids": "2",
        "allergen_exclusions": "орехи, молоко",
    })
    plan_id = menu_id(response)
    with session_scope(factory(client)) as session:
        plan = PlannerService(session).get_document(plan_id)
        request = plan.request_snapshot
    assert request.excluded_ingredient_ids == [1, 2]
    assert request.allergen_exclusions == ["milk", "tree_nuts"]
    used = {item.ingredient_id for entry in plan.entries for item in entry.ingredients}
    assert used.isdisjoint({1, 2})


def test_start_post_rejects_unknown_allergen_with_hint(client: TestClient) -> None:
    seed_catalog(client)
    response = post(client, "/start", {
        **_two_members(), "duration_days": "7",
        "allergen_exclusions": "киви",
    })
    assert response.status_code == 400
    assert "Не распознан аллерген" in response.text
    assert "киви" in response.text
    assert "молоко, яйца, рыба, орехи" in response.text


def test_start_page_shows_budget_mode_choice(client: TestClient) -> None:
    response = client.get("/start")
    assert response.status_code == 200
    text = response.text
    assert 'name="budget_mode"' in text
    assert 'value="any"' in text and 'value="economy"' in text
    assert "Экономно" in text
    # По умолчанию — «любой»: чекбокс/радио economy не выбран.
    assert 'value="economy" required checked' not in text


def test_start_saves_economy_mode_in_request_snapshot(client: TestClient) -> None:
    seed_catalog(client)
    response = post(client, "/start", {
        **_two_members(), "duration_days": "7", "budget_mode": "economy",
    })
    plan_id = menu_id(response)
    with session_scope(factory(client)) as session:
        plan = PlannerService(session).get_document(plan_id)
        request = plan.request_snapshot
    assert request.budget_mode == "economy"
    assert request.budget_kopecks is None  # цены не включаются


def test_start_default_budget_mode_is_any(client: TestClient) -> None:
    seed_catalog(client)
    plan_id = menu_id(post(client, "/start", {**_two_members(), "duration_days": "7"}))
    with session_scope(factory(client)) as session:
        plan = PlannerService(session).get_document(plan_id)
    assert plan.request_snapshot.budget_mode == "any"


def test_start_rejects_unknown_budget_mode(client: TestClient) -> None:
    seed_catalog(client)
    response = post(client, "/start", {
        **_two_members(), "duration_days": "7", "budget_mode": "premium",
    })
    assert response.status_code == 400
    assert "уровень бюджета" in response.text


def test_start_page_shows_extended_survey_fields_and_presets(client: TestClient) -> None:
    """P2-02: необязательные поля времени/сложности/порций и пресеты на /start."""
    response = client.get("/start")
    assert response.status_code == 200
    text = response.text
    assert 'name="max_total_min"' in text
    assert 'name="difficulty"' in text
    assert 'name="cook_servings"' in text
    assert 'name="exclude_spicy"' in text and 'name="prefer_light"' in text and 'name="avoid_oven"' in text
    for label in ("Семейное", "Экономное", "Детское", "ПП", "Быстрое", "Без духовки"):
        assert label in text
    # Пресеты — кнопки отдельной GET-формы: без JS отправят /start?preset=…
    assert 'action="/start"' in text
    assert 'name="preset" value="economy"' in text
    assert "data-preset-values" in text


def test_start_preset_query_prefills_form_without_js(client: TestClient) -> None:
    """P2-02: GET /start?preset=economy заполняет поля на сервере (прогрессивное улучшение)."""
    economy = client.get("/start?preset=economy")
    assert economy.status_code == 200
    assert 'value="economy" required checked' in economy.text
    assert 'name="max_total_min" type="number" min="1" max="1440" step="1" value="45"' in economy.text
    assert '<option value="medium" selected>' in economy.text
    assert "Экономное:" in economy.text

    kids = client.get("/start?preset=kids")
    assert kids.status_code == 200
    assert 'name="exclude_spicy" value="1" checked' in kids.text
    assert '<option value="easy" selected>' in kids.text
    assert 'value="economy" required checked' not in kids.text

    no_oven = client.get("/start?preset=no_oven")
    assert no_oven.status_code == 200
    assert 'name="avoid_oven" value="1" checked' in no_oven.text


def test_start_saves_extended_fields_in_request_snapshot(client: TestClient) -> None:
    """P2-02: расширенные поля с /start сохраняются в снимке анкеты."""
    seed_catalog(client)
    response = post(client, "/start", {
        **_two_members(), "duration_days": "7",
        "max_total_min": "30", "difficulty": "easy", "cook_servings": "4",
        "exclude_spicy": "1", "prefer_light": "1",
    })
    plan_id = menu_id(response)
    with session_scope(factory(client)) as session:
        plan = PlannerService(session).get_document(plan_id)
        request = plan.request_snapshot
    assert request.max_total_min == 30
    assert request.difficulty == "easy"
    assert request.cook_servings == 4
    assert request.exclude_spicy is True
    assert request.prefer_light is True
    assert request.avoid_oven is False


def test_start_default_extended_fields_are_empty(client: TestClient) -> None:
    """P2-02: без новых полей анкета прежняя (все новые поля — дефолты)."""
    seed_catalog(client)
    plan_id = menu_id(post(client, "/start", {**_two_members(), "duration_days": "7"}))
    with session_scope(factory(client)) as session:
        request = PlannerService(session).get_document(plan_id).request_snapshot
    assert request.max_total_min is None
    assert request.difficulty is None
    assert request.cook_servings is None
    assert request.exclude_spicy is False
    assert request.prefer_light is False
    assert request.avoid_oven is False


@pytest.mark.parametrize(("field", "value", "message"), [
    ("max_total_min", "0", "Время готовки"),
    ("max_total_min", "abc", "Время готовки"),
    ("cook_servings", "0", "Число порций"),
    ("cook_servings", "100", "Число порций"),
    ("difficulty", "expert", "сложность блюд"),
])
def test_start_rejects_invalid_extended_fields(
    client: TestClient, field: str, value: str, message: str,
) -> None:
    seed_catalog(client)
    response = post(client, "/start", {
        **_two_members(), "duration_days": "7", field: value,
    })
    assert response.status_code == 400
    assert message in response.text


def test_menu_shopping_navigation_shows_back_arrow_and_keeps_origin(client: TestClient) -> None:
    seed_catalog(client)
    plan_id = menu_id(post(client, "/start", {**_two_members(), "duration_days": "7"}))

    menu = client.get(f"/menu?id={plan_id}")
    assert f'href="/shopping?id={plan_id}&amp;from=menu"' in menu.text
    assert "Список покупок" in menu.text
    assert "Список покупок →" not in menu.text

    shopping = client.get(f"/shopping?id={plan_id}&from=menu")
    assert shopping.status_code == 200
    assert f'href="/menu?id={plan_id}"' in shopping.text
    assert "← Вернуться к меню" in shopping.text

    from_plan = client.get(f"/shopping?id={plan_id}&from=plan")
    assert from_plan.status_code == 200
    assert f'href="/plan?id={plan_id}"' in from_plan.text

    match = re.search(r'name="ingredient_id" value="(\d+)"', shopping.text)
    assert match is not None
    checked = post(client, "/shopping/check", {
        "plan_id": str(plan_id), "ingredient_id": match.group(1),
        "previous": "0", "bought": "on", "from": "menu",
    })
    assert checked.status_code == 303
    assert checked.headers["location"] == f"/shopping?id={plan_id}&from=menu"
