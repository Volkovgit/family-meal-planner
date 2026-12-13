"""Тесты быстрого потока меню: расширение порций и генерация без техники."""
from __future__ import annotations

from datetime import date
from decimal import Decimal

from sqlalchemy.orm import Session

from app.services.contracts import (
    FamilyProfile,
    Member,
    PortionRules,
    Recipe,
    RecipeIngredient,
    Tool,
)
from app.services.planner.quick import generate_quick_menu, quick_recipes
from app.services.profile.service import ProfileService
from app.services.recipes.service import CatalogService
from tests.factories import make_ingredient, make_recipe

START = date(2026, 12, 7)  # понедельник, ключ недели 2026-W50
MEMBERS = [
    Member(id="d", label="Даша", kcal_target=Decimal("2000")),
    Member(id="s", label="Саша", kcal_target=Decimal("2600")),
]
MEAL_KCAL = {"zavtrak": "390", "obed": "600", "uzhin": "480"}
_RECIPES_PER_MEAL = 8


def _seed_catalog(session: Session) -> None:
    """24 рецепта (8 на приём) с отдельным ингредиентом и инструментами."""
    catalog = CatalogService(session)
    for tool_id in ("stove", "pot", "oven"):
        catalog.add_tool(Tool(id=tool_id, name=tool_id, kind="appliance"))
    recipe_id = 1
    for meal, kcal in MEAL_KCAL.items():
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


def _day_kcal(result, member_id: str, day: int) -> Decimal:
    assert result.plan is not None
    return sum(
        (portion.nutrients.kcal
         for entry in result.plan.entries if entry.day == day
         for portion in entry.portions if portion.member_id == member_id),
        Decimal(0),
    )


def test_quick_menu_uses_feedback(session: Session) -> None:
    _seed_catalog(session)
    from app.services.feedback import FeedbackService

    feedback = FeedbackService(session)
    feedback.set_verdict("s1", 2, "like")
    feedback.set_verdict("s1", 3, "dislike")

    generation = generate_quick_menu(
        session, members=MEMBERS, excluded_ingredient_ids=[],
        duration_days=7, start_date=START, session_id="s1",
    )

    assert generation.result.status == "ready", generation.result.reasons
    assert generation.result.plan is not None
    used = {entry.recipe_id for entry in generation.result.plan.entries}
    assert 3 not in used
    assert 2 in used
    assert generation.result.plan.request_snapshot.liked_recipe_ids == [2]
    assert generation.result.plan.request_snapshot.disliked_recipe_ids == [3]


def test_quick_menu_keeps_scoped_feedback_in_request(session: Session) -> None:
    _seed_catalog(session)
    from app.services.feedback import FeedbackService

    feedback = FeedbackService(session)
    feedback.set_verdict("s1", 2, "like", meal_slot="zavtrak")
    feedback.set_verdict("s1", 3, "dislike", meal_slot="obed")

    generation = generate_quick_menu(
        session, members=MEMBERS, excluded_ingredient_ids=[],
        duration_days=7, start_date=START, session_id="s1",
    )

    assert generation.result.status == "ready", generation.result.reasons
    assert generation.result.plan is not None
    snapshot = generation.result.plan.request_snapshot
    assert snapshot.liked_recipe_ids_by_slot["zavtrak"] == [2]
    assert snapshot.liked_recipe_ids_by_slot["obed"] == []
    assert snapshot.disliked_recipe_ids_by_slot["obed"] == [3]
    assert snapshot.disliked_recipe_ids_by_slot["zavtrak"] == []
    assert snapshot.liked_recipe_ids == []
    assert snapshot.disliked_recipe_ids == []
    used_by_obed = {
        entry.recipe_id for entry in generation.result.plan.entries if entry.meal == "obed"
    }
    assert 3 not in used_by_obed


def test_quick_menu_handles_2600_kcal(session: Session) -> None:
    _seed_catalog(session)

    generation = generate_quick_menu(
        session, members=MEMBERS, excluded_ingredient_ids=[],
        duration_days=7, start_date=START,
    )

    assert generation.result.status == "ready", generation.result.reasons
    assert generation.plan_id is not None
    for day in range(7):
        assert abs(_day_kcal(generation.result, "s", day) - Decimal(2600)) <= Decimal(130)


def test_quick_menu_uses_all_equipment_and_no_tool_block(session: Session) -> None:
    """Профиль без инструментов не блокирует генерацию: доступно всё оборудование."""
    _seed_catalog(session)
    ProfileService(session).save_profile(FamilyProfile(
        members=MEMBERS, restrictions_answered=True, tools_answered=True,
        available_tool_ids=[],
    ))

    generation = generate_quick_menu(
        session, members=MEMBERS, excluded_ingredient_ids=[],
        duration_days=7, start_date=START,
    )

    assert generation.result.status == "ready", generation.result.reasons
    assert generation.result.plan is not None
    assert generation.result.plan.request_snapshot.available_tool_ids
    tool_codes = {
        issue.code for issue in generation.result.plan.validation.issues
    }
    assert "tool_missing" not in tool_codes


def test_quick_menu_excludes_chosen_ingredient(session: Session) -> None:
    _seed_catalog(session)

    generation = generate_quick_menu(
        session, members=MEMBERS, excluded_ingredient_ids=[1],
        duration_days=7, start_date=START,
    )

    assert generation.result.status == "ready", generation.result.reasons
    assert generation.result.plan is not None
    used = {
        item.ingredient_id
        for entry in generation.result.plan.entries for item in entry.ingredients
    }
    assert 1 not in used


def test_quick_recipes_raise_only_portions() -> None:
    recipe = make_recipe(
        portion_rules=PortionRules(min=Decimal("0.5"), max=Decimal("1"), step=Decimal("0.25")),
    )

    changed = quick_recipes([recipe])[0]

    assert changed.portion_rules is not None
    assert changed.portion_rules.max == Decimal("3")
    assert changed.portion_rules.step == Decimal("0.25")
    assert changed.scale_rules is not None
    assert changed.scale_rules.max == Decimal("8")
    # Исходный рецепт не изменён.
    assert recipe.portion_rules is not None
    assert recipe.portion_rules.max == Decimal("1")


def test_quick_recipes_keeps_larger_own_max() -> None:
    recipe = make_recipe(
        portion_rules=PortionRules(min=Decimal("0.5"), max=Decimal("5"), step=Decimal("0.25")),
    )

    changed = quick_recipes([recipe])[0]

    assert changed.portion_rules is not None
    assert changed.portion_rules.max == Decimal("5")


def test_quick_menu_works_without_profile(session: Session) -> None:
    """Профиля нет — анкета собирается вручную, меню всё равно готовится."""
    _seed_catalog(session)
    assert ProfileService(session).get_profile() is None

    generation = generate_quick_menu(
        session, members=MEMBERS, excluded_ingredient_ids=[],
        duration_days=7, start_date=START,
    )

    assert generation.result.status == "ready", generation.result.reasons
    assert generation.plan_id is not None
    assert ProfileService(session).get_week_request("2026-W50") is not None
