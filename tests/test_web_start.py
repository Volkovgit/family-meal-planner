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
    RecipeMetadata,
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


def _seed_short_breakfast_catalog(client: TestClient) -> None:
    """Каталог, где после аллергенов остаётся только 2 завтрака — окно 4 не собирается."""
    with session_scope(factory(client)) as session:
        catalog = CatalogService(session)
        for tool_id in ("stove", "pot"):
            catalog.add_tool(Tool(id=tool_id, name=tool_id, kind="appliance"))
        recipe_id = 1
        full_allergens = [["milk"], ["milk"], ["tree_nuts"], ["tree_nuts"], [], [], [], []]
        short_breakfast = [["milk"], ["milk"], ["tree_nuts"], ["tree_nuts"], [], []]
        allergens_by_meal = {
            "zavtrak": short_breakfast,
            "obed": full_allergens,
            "uzhin": full_allergens,
        }
        for meal, kcal in _MEAL_KCAL.items():
            for allergens in allergens_by_meal[meal]:
                ingredient = make_ingredient(
                    id=recipe_id, name=f"Продукт {recipe_id}", composition_reviewed=True,
                    allergens=list(allergens),
                )
                catalog.add_ingredient(ingredient)
                recipe = _recipe(recipe_id, meal, kcal, ingredient.id).model_copy(update={
                    "metadata": RecipeMetadata(
                        primary_meal=meal, meal_types=[meal], total_min=30, active_min=15,
                        allergens=list(allergens),
                    ),
                })
                catalog.add_recipe(recipe)
                recipe_id += 1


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


def test_start_default_mode_is_simple_with_only_members_and_duration(client: TestClient) -> None:
    """По умолчанию `/start` — простой режим: только «Кто ест», период и переключатель."""
    _save_profile(client, allergen_exclusions=["молоко"])
    response = client.get("/start")
    assert response.status_code == 200
    text = response.text
    assert 'name="mode" value="simple"' in text
    assert 'href="/start?mode=simple" aria-current="page"' in text
    assert 'href="/start?mode=advanced" aria-current="page"' not in text
    assert 'href="/start?mode=advanced"' in text
    assert 'aria-label="Режим составления меню"' in text
    assert 'name="member_label"' in text and 'name="member_kcal"' in text
    assert 'name="duration_days"' in text
    assert "data-generating-submit" in text
    for hidden in (
        'name="excluded_ingredient_ids"',
        'name="allergen_exclusions"',
        'name="meals_per_day"',
        'name="add_snacks"',
        'name="snacks_per_day"',
        'name="max_total_min"',
        'name="budget_mode"',
        'name="difficulty"',
        'name="cook_servings"',
        'name="exclude_spicy"',
        'name="prefer_light"',
        'name="avoid_oven"',
        'name="cook_two_days"',
        "Пресеты меню",
        "Из настроек семьи",
    ):
        assert hidden not in text


def test_start_advanced_mode_shows_all_fieldsets_and_presets(client: TestClient) -> None:
    """Режим `advanced` показывает все прежние пункты `/start` и пресеты."""
    seed_catalog(client)
    _save_profile(client, allergen_exclusions=["молоко"])
    response = client.get("/start?mode=advanced")
    assert response.status_code == 200
    text = response.text
    assert 'name="mode" value="advanced"' in text
    assert 'href="/start?mode=advanced" aria-current="page"' in text
    assert 'href="/start?mode=simple" aria-current="page"' not in text
    assert 'href="/start?mode=simple"' in text
    assert "Из настроек семьи" in text
    assert "Пресеты меню" in text and "data-preset-values" in text
    for field in (
        'name="excluded_ingredient_ids"',
        'name="allergen_exclusions"',
        'name="meals_per_day"',
        'name="add_snacks"',
        'name="snacks_per_day"',
        'name="max_total_min"',
        'name="budget_mode"',
        'name="difficulty"',
        'name="cook_servings"',
        'name="exclude_spicy"',
        'name="prefer_light"',
        'name="avoid_oven"',
        'name="cook_two_days"',
    ):
        assert field in text
    assert text.count('name="mode" value="advanced"') == 2  # основная форма и GET-форма пресетов


def test_start_simple_post_uses_defaults_for_hidden_fields(client: TestClient) -> None:
    """Простая форма без скрытых полей валидно генерирует меню с дефолтами."""
    seed_catalog(client)
    response = post(client, "/start", {**_two_members(), "duration_days": "7", "mode": "simple"})
    plan_id = menu_id(response)
    with session_scope(factory(client)) as session:
        request = PlannerService(session).get_document(plan_id).request_snapshot
    assert len(request.members) == 2
    assert request.meals_per_day == 3
    assert request.snacks_per_day == 0
    assert request.budget_mode == "any"
    assert request.excluded_ingredient_ids == []
    assert request.allergen_exclusions == []
    assert request.max_total_min is None
    assert request.difficulty is None
    assert request.cook_servings is None
    assert request.exclude_spicy is False
    assert request.prefer_light is False
    assert request.avoid_oven is False
    assert request.cook_two_days is False


def test_start_simple_error_keeps_simple_mode(client: TestClient) -> None:
    """Ошибка простой формы перерисовывает её в простом режиме с введёнными значениями."""
    response = post(client, "/start", {
        "member_id": [""], "member_label": ["Даша"], "member_kcal": ["0"],
        "duration_days": "7", "mode": "simple",
    })
    assert response.status_code == 400
    text = response.text
    assert "Калорийность должна быть от 1 до 20000 ккал" in text
    assert 'value="Даша"' in text
    assert 'name="mode" value="simple"' in text
    assert 'href="/start?mode=simple" aria-current="page"' in text
    assert 'name="budget_mode"' not in text
    assert "Пресеты меню" not in text


def test_start_advanced_error_keeps_advanced_mode_and_values(client: TestClient) -> None:
    """Ошибка расширенной формы сохраняет расширенный режим и введённые поля."""
    response = post(client, "/start", {
        **_two_members(), "duration_days": "7", "mode": "advanced",
        "allergen_exclusions": "киви",
    })
    assert response.status_code == 400
    text = response.text
    assert "Не распознан аллерген" in text
    assert 'name="allergen_exclusions" value="киви"' in text
    assert 'name="mode" value="advanced"' in text
    assert 'href="/start?mode=advanced" aria-current="page"' in text
    assert 'name="budget_mode"' in text


def test_start_has_snacks_selector(client: TestClient) -> None:
    response = client.get("/start?mode=advanced")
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
    assert re.search(r"<summary>Перекус \(пул\) · \d+ рецепт", candidates_page.text)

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


@pytest.mark.parametrize(
    "rows",
    [
        {"member_id": ["d", "s"], "member_label": ["", "Саша"], "member_kcal": ["", "2600"]},
        {
            "member_0": ["d||"], "member_1": ["s|Саша|2600"],
            "member_label": ["", "Саша"], "member_kcal": ["", "2600"],
        },
    ],
)
def test_start_empty_existing_member_is_rejected_not_skipped(client: TestClient, rows: Fields) -> None:
    """Пустая строка с сохранённым id — ошибка у полей, а не меню для остальных."""
    seed_catalog(client)
    response = post(client, "/start", {**rows, "duration_days": "7"})
    assert response.status_code == 400
    text = response.text
    assert "Укажите имя и калорийность каждого человека" in text
    assert 'id="err-member_label-0"' in text
    assert 'id="err-member_kcal-0"' in text
    assert 'name="member_id" value="d"' in text
    assert 'value="Саша"' in text


def test_start_error_summary_is_single_block_with_correct_grammar(client: TestClient) -> None:
    missing_kcal = post(client, "/start", {
        "member_id": [""], "member_label": ["Даша"], "member_kcal": [""], "duration_days": "7",
    })
    assert missing_kcal.status_code == 400
    body = missing_kcal.text
    assert "Проверьте введённые данные" not in body
    assert 'id="form-errors"' in body
    assert "Найдено: 1 ошибка" in body
    assert "отмечено 1 ошибка" not in body
    assert "Укажите калорийность" in body
    assert "Укажите имя и калорийность" not in body

    empty = post(client, "/start", {
        "member_id": [""], "member_label": [""], "member_kcal": [""], "duration_days": "7",
    })
    assert empty.status_code == 400
    assert "Найдено: 2 ошибки" in empty.text
    assert "Укажите имя и калорийность каждого человека" in empty.text


def test_start_advanced_preset_hint_shows_default_and_selected(client: TestClient) -> None:
    default = client.get("/start?mode=advanced")
    assert default.status_code == 200
    assert "Пресет не выбран — действуют значения ниже." in default.text
    assert "data-preset-hint" in default.text
    economy = client.get("/start?mode=advanced&preset=economy")
    assert economy.status_code == 200
    assert "Экономное: недорогие блюда из привычных продуктов, до 45 минут." in economy.text
    assert "Пресет не выбран — действуют значения ниже." not in economy.text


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


def test_start_simple_has_setup_link_and_restrictions_note(client: TestClient) -> None:
    plain = client.get("/start")
    assert plain.status_code == 200
    assert '<a href="/setup">Настройки семьи</a>' in plain.text
    assert "Ограничения из ваших настроек семьи уже учтены автоматически." not in plain.text
    _save_profile(client, allergen_exclusions=["молоко"])
    text = client.get("/start").text
    assert '<a href="/setup">Настройки семьи</a>' in text
    assert "Ограничения из ваших настроек семьи уже учтены автоматически." in text
    assert "Из настроек семьи" not in text


def test_start_simple_relaxes_repeat_window_with_profile_allergens(client: TestClient) -> None:
    _seed_short_breakfast_catalog(client)
    _save_profile(client, allergen_exclusions=["молоко", "орехи"], no_repeat_days=4)
    response = post(client, "/start", {
        **_two_members(), "duration_days": "7", "mode": "simple",
    })
    plan_id = menu_id(response)
    with session_scope(factory(client)) as session:
        plan = PlannerService(session).get_document(plan_id)
    assert plan.request_snapshot.no_repeat_days == 2
    assert plan.request_snapshot.allergen_exclusions == ["milk", "tree_nuts"]
    assert len(plan.entries) == 21


def test_start_page_prefills_members_and_exclusions_from_profile(client: TestClient) -> None:
    seed_catalog(client)
    _save_profile(
        client,
        excluded_ingredient_ids=[1],
        allergen_exclusions=["молоко", "орехи"],
    )

    response = client.get("/start?mode=advanced")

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
    response = client.get("/start?mode=advanced")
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
    response = client.get("/start?mode=advanced")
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
    """P2-02: GET /start?mode=advanced&preset=economy заполняет поля на сервере (без JS)."""
    economy = client.get("/start?mode=advanced&preset=economy")
    assert economy.status_code == 200
    assert 'value="economy" required checked' in economy.text
    assert 'name="max_total_min" type="number" min="1" max="1440" step="1" value="45"' in economy.text
    assert '<option value="medium" selected>' in economy.text
    assert "Экономное:" in economy.text
    assert 'name="mode" value="advanced"' in economy.text

    kids = client.get("/start?mode=advanced&preset=kids")
    assert kids.status_code == 200
    assert 'name="exclude_spicy" value="1" checked' in kids.text
    assert '<option value="easy" selected>' in kids.text
    assert 'value="economy" required checked' not in kids.text

    no_oven = client.get("/start?mode=advanced&preset=no_oven")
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


def test_start_no_js_edit_prefers_visible_members_over_packed(client: TestClient) -> None:
    """P15: без JS скрытые member_<n> устарели — берутся видимые имя/ккал и member_id."""
    seed_catalog(client)
    response = post(client, "/start", {
        "member_id": ["d", ""],
        "member_label": ["  Тест Без JS  ", "Саша"],
        "member_kcal": ["2100", "2600"],
        "member_0": ["d|Даша|2000"],
        "member_1": ["s|Саша|2600"],
        "duration_days": "7",
    })
    plan_id = menu_id(response)
    with session_scope(factory(client)) as session:
        plan = PlannerService(session).get_document(plan_id)
        members = plan.request_snapshot.members
        assert [(m.id, m.label, m.kcal_target) for m in members] == [
            ("d", "Тест Без JS", Decimal("2100")),
            ("s", "Саша", Decimal("2600")),
        ]


def test_start_no_js_invalid_visible_kcal_not_masked_by_packed(client: TestClient) -> None:
    seed_catalog(client)
    response = post(client, "/start", {
        "member_id": ["d"],
        "member_label": ["Тест Без JS"],
        "member_kcal": ["0"],
        "member_0": ["d|Даша|2000"],
        "duration_days": "7",
    })
    assert response.status_code == 400
    assert "Калорийность должна быть от 1 до 20000 ккал" in response.text
    assert 'value="Тест Без JS"' in response.text
    assert 'value="0"' in response.text


def test_start_advanced_has_setup_link_even_when_profile_empty(client: TestClient) -> None:
    """P25: в расширенном режиме ссылка на /setup видна и без сохранённого профиля."""
    fresh = client.get("/start?mode=advanced")
    assert fresh.status_code == 200
    assert fresh.text.count('href="/setup"') == 1
    assert '<a href="/setup">Настройки семьи</a>' in fresh.text

    _save_profile(client, allergen_exclusions=["молоко"])
    filled = client.get("/start?mode=advanced")
    assert filled.text.count('href="/setup"') == 1
    assert "Из настроек семьи:" in filled.text


def test_start_cook_two_days_help_is_accurate_and_accessible(client: TestClient) -> None:
    """P27: подсказка не обещает уникальный завтрак и удвоение порций; чекбокс связан с подсказкой."""
    text = client.get("/start?mode=advanced").text
    assert 'id="cook-two-days-check"' in text
    assert 'for="cook-two-days-check"' in text
    assert 'aria-describedby="cook-two-days-hint"' in text
    assert 'id="cook-two-days-hint"' in text
    assert "завтрак каждый день новый" not in text
    assert "удвоится" not in text
    assert "Порции на два дня не удваиваются" in text
    assert "Не повторять одно блюдо (дней)" in text


def test_start_max_total_min_label_is_readable(client: TestClient) -> None:
    text = client.get("/start?mode=advanced").text
    assert "Максимальное время готовки, минут" in text
    assert "Готовим быстро — до, минут" not in text
