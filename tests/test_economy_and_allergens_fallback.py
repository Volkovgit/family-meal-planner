"""Мягкий «эконом» и fallback по непроверенному составу (2026-12-19).

Проверяет приёмочный демо-каталог: меню в эконом-режиме собирается целиком
(7 и 31 день, окно повторов 2), аллерген-ограничение с непроверенным составом
даёт готовое меню с явным предупреждением, а известные аллергены и точные
исключения по-прежнему не допускаются.
"""
from __future__ import annotations

from collections.abc import Iterator
from datetime import date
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
    MEALS,
    FamilyProfile,
    Member,
    MenuPlan,
    Recipe,
    RecipeIngredient,
    RecipeMetadata,
)
from app.services.planner.affordability import ECONOMY_TIER, cost_tier
from app.services.planner.filtering import filter_recipes
from app.services.planner.quick import generate_quick_menu
from app.services.planner.search import generate
from app.services.planner.service import PlannerService
from app.services.profile.service import ProfileService
from app.services.recipes.bundle import CatalogBundle, import_bundle
from app.services.recipes.service import CatalogService
from app.web.routes import pages
from tests.factories import make_ingredient, make_recipe, make_request

BUNDLE = Path(__file__).resolve().parents[1] / "data" / "seed" / "acceptance-bundle.json"
START = date(2026, 12, 7)  # понедельник, ключ недели 2026-W50
MEMBERS = [Member(id="a", label="Аня", kcal_target=Decimal("1800"))]
MEMBERS_TWO = [
    Member(id="a", label="Аня", kcal_target=Decimal("1800")),
    Member(id="b", label="Борис", kcal_target=Decimal("2400")),
]
WARNING_COMPOSITION = (
    "У части блюд состав не проверен — проверьте аллергены в карточке/настройках"
)


def _seed_acceptance(session: Session) -> None:
    bundle = CatalogBundle.model_validate_json(BUNDLE.read_text(encoding="utf-8"))
    import_bundle(session, bundle)
    session.flush()


def _all_meals_recipe(recipe_id: int, ingredient_id: int, title: str) -> Recipe:
    return make_recipe(
        id=recipe_id,
        title=title,
        ingredients=[RecipeIngredient(
            ingredient_id=ingredient_id, quantity=Decimal("200"), unit="g",
        )],
        metadata=RecipeMetadata(
            primary_meal="zavtrak", meal_types=list(MEALS), total_min=30, active_min=15,
        ),
    )


def test_economy_menu_is_ready_on_acceptance_catalog(session: Session) -> None:
    """Эконом-режим собирает все 21 слот на демо-каталоге и предпочитает дешёвые блюда."""
    _seed_acceptance(session)
    generation = generate_quick_menu(
        session, members=MEMBERS, excluded_ingredient_ids=[],
        duration_days=7, start_date=START, budget_mode="economy",
        max_total_min=45, difficulty="medium",
    )

    result = generation.result
    assert result.status == "ready", result.reasons
    assert generation.plan_id is not None
    assert result.plan is not None
    assert len(result.plan.entries) == 21
    assert not any(issue.code == "empty_slot" for issue in result.plan.validation.issues)
    assert result.diagnostics.get("budget_mode") == "economy"
    assert result.diagnostics.get("economy_relaxed") == "1"
    assert "эконом" in result.diagnostics.get("economy_warning", "").casefold()
    assert any("эконом" in reason.casefold() for reason in result.reasons)

    catalog = CatalogService(session)
    ingredients = {item.id: item for item in catalog.list_ingredients()}
    recipes = {recipe.id: recipe for recipe in catalog.list_recipes(status="approved")}
    used_ids = {entry.recipe_id for entry in result.plan.entries}
    used_tiers = [cost_tier(recipes[recipe_id], ingredients) for recipe_id in used_ids]
    assert any(tier <= ECONOMY_TIER for tier in used_tiers), used_tiers


def test_economy_menu_ready_for_two_members_on_acceptance_catalog(
    session: Session,
) -> None:
    """Эконом на дефолтной семье из 2 едоков собирает все 21 приём за 7 дней.

    «Удобные» недорогие рецепты до 45 минут не покрывают калорийность
    Бориса (2400 ккал) на окне повторов — пул кандидатов не должен из-за
    мягких предпочтений терять остальные блюда.
    """
    _seed_acceptance(session)
    generation = generate_quick_menu(
        session, members=MEMBERS_TWO, excluded_ingredient_ids=[],
        duration_days=7, start_date=START, budget_mode="economy",
        max_total_min=45, difficulty="medium",
    )

    result = generation.result
    assert result.status == "ready", result.reasons
    assert result.plan is not None
    assert len(result.plan.entries) == 21
    assert result.plan.validation.ok
    assert not any(issue.code == "empty_slot" for issue in result.plan.validation.issues)
    assert result.diagnostics.get("budget_mode") == "economy"
    assert result.diagnostics.get("economy_relaxed") == "1"
    assert "эконом" in result.diagnostics.get("economy_warning", "").casefold()
    assert generation.plan_id is not None


def test_economy_retries_full_pool_when_cheap_pool_cannot_cover_calories(
    session: Session,
) -> None:
    """2 едока, окно повторов 2: дешёвый пул проходит по числу, но не по ккал — retry."""
    _seed_acceptance(session)
    ProfileService(session).save_profile(FamilyProfile(
        members=MEMBERS_TWO, restrictions_answered=True, tools_answered=True,
        available_tool_ids=[], no_repeat_days=2,
    ))
    session.flush()

    generation = generate_quick_menu(
        session, members=MEMBERS_TWO, excluded_ingredient_ids=[],
        duration_days=7, start_date=START, budget_mode="economy",
    )

    result = generation.result
    assert result.status == "ready", result.reasons
    assert result.plan is not None
    assert len(result.plan.entries) == 21
    assert result.diagnostics.get("economy_relaxed") == "1"
    assert "эконом" in result.diagnostics.get("economy_warning", "").casefold()


def test_economy_menu_31_days_is_ready_on_acceptance_catalog(session: Session) -> None:
    """31-дневное меню в эконом-режиме тоже собирается без пустых слотов."""
    _seed_acceptance(session)
    generation = generate_quick_menu(
        session, members=MEMBERS, excluded_ingredient_ids=[],
        duration_days=31, start_date=START, budget_mode="economy",
        max_total_min=45, difficulty="medium",
    )

    result = generation.result
    assert result.status == "ready", result.reasons
    assert result.plan is not None
    assert len(result.plan.entries) == 93
    assert not any(issue.code == "empty_slot" for issue in result.plan.validation.issues)
    assert result.diagnostics.get("economy_relaxed") == "1"


def test_economy_retries_with_relaxed_pool_when_strict_pool_cannot_fill(
    session: Session,
) -> None:
    """Окно повторов 2: дешёвых рецептов хватает по числу, но не по калориям — retry."""
    _seed_acceptance(session)
    ProfileService(session).save_profile(FamilyProfile(
        members=MEMBERS, restrictions_answered=True, tools_answered=True,
        available_tool_ids=[], no_repeat_days=2,
    ))
    session.flush()

    generation = generate_quick_menu(
        session, members=MEMBERS, excluded_ingredient_ids=[],
        duration_days=7, start_date=START, budget_mode="economy",
    )

    result = generation.result
    assert result.status == "ready", result.reasons
    assert result.plan is not None
    assert len(result.plan.entries) == 21
    assert result.diagnostics.get("economy_relaxed") == "1"


def test_allergen_menu_ready_with_composition_unknown_warning(session: Session) -> None:
    """При аллергии меню собирается, но предупреждение о непроверенном составе видно."""
    _seed_acceptance(session)
    generation = generate_quick_menu(
        session, members=MEMBERS, excluded_ingredient_ids=[],
        duration_days=7, start_date=START, allergen_exclusions=["арахис"],
    )

    result = generation.result
    assert result.status == "ready", result.reasons
    assert result.plan is not None
    assert len(result.plan.entries) == 21
    assert result.diagnostics.get("composition_fallback") == "1"
    assert result.diagnostics.get("composition_unknown_warning") == WARNING_COMPOSITION
    assert WARNING_COMPOSITION in result.reasons
    assert any(
        issue.code == "ingredient_data_missing"
        and "состав ингредиентов не проверен" in issue.message
        for issue in result.plan.validation.issues
    )
    assert not result.plan.validation.ok

    catalog = CatalogService(session)
    ingredients = {item.id: item for item in catalog.list_ingredients()}
    recipes = {recipe.id: recipe for recipe in catalog.list_recipes(status="approved")}
    used_ids = {entry.recipe_id for entry in result.plan.entries}
    # Рецепт с известным арахисом (метаданные или продукт) в меню не попал.
    for recipe_id in used_ids:
        recipe = recipes[recipe_id]
        assert "peanut" not in recipe.metadata.allergens
        assert all(
            "peanut" not in ingredients[item.ingredient_id].allergens
            for item in recipe.ingredients
        )


def test_composition_unknown_strict_when_reviewed_pool_is_sufficient() -> None:
    """Если проверенных рецептов хватает, непроверенные не добавляются."""
    checked = make_ingredient(1, name="Картофель", composition_reviewed=True)
    unknown = make_ingredient(2, name="Секрет", composition_reviewed=False)
    reviewed = [
        _all_meals_recipe(recipe_id, 1, f"Проверенный {recipe_id}")
        for recipe_id in range(1, 13)
    ]
    unreviewed = _all_meals_recipe(100, 2, "Непроверенный")
    request = make_request(allergen_exclusions=["milk"])

    result = filter_recipes(
        [*reviewed, unreviewed], request, {1: checked, 2: unknown},
    )

    available_ids = {recipe.id for recipe in result.by_meal["zavtrak"]}
    assert available_ids == set(range(1, 13))
    assert {item.recipe_id: item.reason for item in result.excluded} == {
        100: "composition_unknown:2",
    }


def test_composition_fallback_keeps_known_allergen_and_exclusions_blocked() -> None:
    """Fallback не пропускает известный аллерген и точное исключение продукта."""
    milk = make_ingredient(1, name="Молоко", composition_reviewed=False, allergens=["milk"])
    secret = make_ingredient(2, name="Секрет", composition_reviewed=False)
    excluded_ingredient = make_ingredient(3, name="Арахис", composition_reviewed=False)
    known_allergen = _all_meals_recipe(1, 1, "Молоко без проверки")
    excluded_recipe = _all_meals_recipe(2, 3, "Арахис без проверки")
    unknown_recipe = _all_meals_recipe(3, 2, "Секретный состав")
    request = make_request(allergen_exclusions=["milk"], excluded_ingredient_ids=[3])

    result = filter_recipes(
        [known_allergen, excluded_recipe, unknown_recipe],
        request, {1: milk, 2: secret, 3: excluded_ingredient},
    )

    assert sorted(recipe.id for recipe in result.by_meal["zavtrak"]) == [3]
    excluded = {item.recipe_id: item.reason for item in result.excluded}
    assert excluded == {1: "allergen:milk", 2: "excluded_ingredient:3"}


def test_unresolved_composition_failure_message_is_human() -> None:
    """Если меню всё же не собралось, причины говорят по-человечески, без кодов/id."""
    ingredients = {1: make_ingredient(1, name="Секрет", composition_reviewed=False)}
    recipes = [
        _all_meals_recipe(1, 1, "Секретный завтрак"),
        _all_meals_recipe(2, 1, "Секретный обед"),
    ]
    request = make_request(allergen_exclusions=["milk"])

    result = generate(
        request=request, recipes=recipes, ingredients=ingredients,
        deadline_s=5, beam_width=8, max_candidates_per_meal=8,
    )

    assert result.status == "no_solution_found"
    message = " ".join(result.reasons)
    assert "состав не проверен" in message or "состав ингредиентов не проверен" in message
    assert "аллерген" in message.casefold() or "исключ" in message.casefold()
    assert "composition_unknown" not in message
    assert "allergen:" not in message
    assert "id=" not in message


@pytest.fixture()
def client(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Iterator[TestClient]:
    values = dict(DEFAULTS)
    for key in (
        "db_path", "backup_dir", "log_dir", "out_dir", "raw_dir", "imports_dir",
        "seed_dir", "source_checks_dir",
    ):
        values[key] = str(tmp_path / ("web.db" if key == "db_path" else key))
    settings = Settings(values=values)
    monkeypatch.setattr(main, "load_settings", lambda: settings)
    monkeypatch.setattr(pages, "load_settings", lambda: settings)
    monkeypatch.setattr(main, "setup_native_libs", lambda settings: None)
    with TestClient(main.app, base_url="http://127.0.0.1", client=("127.0.0.1", 50000)) as http:
        assert http.get("/start").status_code == 200
        yield http


def _factory(client: TestClient) -> sessionmaker[Session]:
    return cast(sessionmaker[Session], cast(FastAPI, client.app).state.session_factory)


def test_web_start_economy_preset_builds_menu(client: TestClient) -> None:
    """POST /start с полями пресета «Экономное» на демо-каталоге даёт принятое меню."""
    with session_scope(_factory(client)) as session:
        _seed_acceptance(session)
    values: dict[str, Any] = {
        "csrf_token": client.cookies.get("mp_csrf", ""),
        "member_id": [""],
        "member_label": ["Аня"],
        "member_kcal": ["1800"],
        "duration_days": "7",
        "budget_mode": "economy",
        "max_total_min": "45",
        "difficulty": "medium",
    }
    response = client.post(
        "/start", content=urlencode(values, doseq=True),
        headers={"Content-Type": "application/x-www-form-urlencoded"},
        follow_redirects=False,
    )
    assert response.status_code == 303, response.text
    assert response.headers["location"].startswith("/menu?id=")
    plan_id = int(parse_qs(urlsplit(response.headers["location"]).query)["id"][0])

    with session_scope(_factory(client)) as session:
        document = PlannerService(session).get_document(plan_id)
    assert isinstance(document, MenuPlan)
    assert document.request_snapshot.budget_mode == "economy"
    assert len(document.entries) == 21
    page = client.get(f"/menu?id={plan_id}")
    assert page.status_code == 200
    assert "Меню сохранено" in page.text
    # Ослабленный «эконом» виден пользователю на /menu и /plan.
    assert "часть блюд может быть дороже" in page.text
    assert 'id="plan-warnings"' in page.text
    plan_page = client.get(f"/plan?id={plan_id}")
    assert plan_page.status_code == 200
    assert "часть блюд может быть дороже" in plan_page.text

    allergen_response = client.post(
        "/start",
        content=urlencode({**values, "allergen_exclusions": "арахис"}, doseq=True),
        headers={"Content-Type": "application/x-www-form-urlencoded"},
        follow_redirects=False,
    )
    assert allergen_response.status_code == 303, allergen_response.text
    allergen_plan_id = int(
        parse_qs(urlsplit(allergen_response.headers["location"]).query)["id"][0]
    )
    with session_scope(_factory(client)) as session:
        allergen_document = PlannerService(session).get_document(allergen_plan_id)
    assert isinstance(allergen_document, MenuPlan)
    assert allergen_document.request_snapshot.allergen_exclusions == ["peanut"]
    assert len(allergen_document.entries) == 21
    assert any(
        "состав ингредиентов не проверен" in issue.message
        for issue in allergen_document.validation.issues
    )
    # Предупреждение о непроверенном составе показывается на /menu и /plan.
    allergen_page = client.get(f"/menu?id={allergen_plan_id}")
    assert allergen_page.status_code == 200
    assert "состав ингредиентов не проверен" in allergen_page.text
    allergen_plan_page = client.get(f"/plan?id={allergen_plan_id}")
    assert allergen_plan_page.status_code == 200
    assert "состав ингредиентов не проверен" in allergen_plan_page.text


def test_web_start_economy_preset_builds_menu_for_two_members(client: TestClient) -> None:
    """GET /start?preset=economy и POST с 2 едоками (Аня/Борис) дают готовое меню."""
    with session_scope(_factory(client)) as session:
        _seed_acceptance(session)
    preset_page = client.get("/start?preset=economy")
    assert preset_page.status_code == 200
    assert 'value="economy" required checked' in preset_page.text
    assert 'name="max_total_min" type="number" min="1" max="1440" step="1" value="45"' in (
        preset_page.text
    )
    assert "<option value=\"medium\" selected>" in preset_page.text

    values: dict[str, Any] = {
        "csrf_token": client.cookies.get("mp_csrf", ""),
        "member_id": ["", ""],
        "member_label": ["Аня", "Борис"],
        "member_kcal": ["1800", "2400"],
        "duration_days": "7",
        "budget_mode": "economy",
        "max_total_min": "45",
        "difficulty": "medium",
    }
    response = client.post(
        "/start", content=urlencode(values, doseq=True),
        headers={"Content-Type": "application/x-www-form-urlencoded"},
        follow_redirects=False,
    )
    assert response.status_code == 303, response.text
    assert response.headers["location"].startswith("/menu?id=")
    plan_id = int(parse_qs(urlsplit(response.headers["location"]).query)["id"][0])

    with session_scope(_factory(client)) as session:
        document = PlannerService(session).get_document(plan_id)
    assert isinstance(document, MenuPlan)
    assert document.request_snapshot.budget_mode == "economy"
    assert len(document.request_snapshot.members) == 2
    assert len(document.entries) == 21
    assert document.validation.ok
    assert not any(issue.code == "empty_slot" for issue in document.validation.issues)

    page = client.get(f"/menu?id={plan_id}")
    assert page.status_code == 200
    assert "Меню сохранено" in page.text
    assert "черновик" not in page.text.casefold()
    assert "часть блюд может быть дороже" in page.text
    assert 'id="plan-warnings"' in page.text
