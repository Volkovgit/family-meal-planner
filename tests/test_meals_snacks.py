"""Настраиваемое число приёмов пищи и перекусы с лимитом калорий."""
from __future__ import annotations

from decimal import Decimal

import pytest
from pydantic import ValidationError

from app.services.contracts import (
    MenuRequest,
    PortionRules,
    Recipe,
    RecipeIngredient,
    ScaleRules,
)
from app.services.planner.search import generate
from app.services.planner.validate import validate_menu
from app.services.report import render_html, render_text
from tests.factories import make_ingredient, make_recipe, make_request

_MEMBERS_3000 = [{"id": "m1", "label": "Аня", "kcal_target": 3000}]


def _recipe(
    recipe_id: int,
    meal: str,
    kcal: str,
    *,
    base_servings: str = "4",
    portion_rules: PortionRules | None = None,
    scale_rules: ScaleRules | None = None,
) -> Recipe:
    return make_recipe(
        id=recipe_id,
        title=f"{meal}-{recipe_id}",
        meal=meal,
        kcal_per_portion=kcal,
        base_servings=Decimal(base_servings),
        ingredients=[RecipeIngredient(ingredient_id=1, quantity=Decimal("100"), unit="g")],
        tools=("stove", "pot"),
        portion_rules=portion_rules or PortionRules(
            min=Decimal("0.25"), max=Decimal("2"), step=Decimal("0.25"),
        ),
        scale_rules=scale_rules or ScaleRules(
            scalable=True, min=Decimal("0.0625"), max=Decimal("8"),
        ),
    )


def _ingredients() -> dict:
    return {1: make_ingredient(composition_reviewed=True)}


def test_request_slots_and_snack_targets() -> None:
    default = make_request()
    assert default.slots_per_day == 3
    assert default.slot_count == 21
    assert default.slot_specs() == [("zavtrak", 0), ("obed", 0), ("uzhin", 0)]
    assert [default.slot_label(meal, index) for meal, index in default.slot_specs()] == [
        "Завтрак", "Обед", "Ужин",
    ]

    five = make_request(meals_per_day=5)
    assert five.slots_per_day == 5
    assert five.slot_count == 35
    assert five.slot_specs() == [
        ("zavtrak", 0), ("obed", 0), ("priem", 0), ("priem", 1), ("uzhin", 0),
    ]
    assert five.slot_label("priem", 0) == "Дополнительный приём 1"

    mixed = make_request(
        members=_MEMBERS_3000,
        meals_per_day=4,
        snacks_per_day=2,
        snack_max_kcal=Decimal("150"),
    )
    assert mixed.slots_per_day == 6
    assert mixed.slot_count == 42
    assert mixed.slot_specs()[-2:] == [("perekus", 0), ("perekus", 1)]
    assert mixed.slot_label("perekus", 0) == "Перекус 1"
    member = mixed.members[0]
    assert sum(
        mixed.slot_kcal_target(member, meal) for meal, _ in mixed.slot_specs()
    ) == Decimal("3000")


@pytest.mark.parametrize("overrides", [
    {"snacks_per_day": 1, "snack_max_kcal": Decimal("1800")},
    {"meals_per_day": 2},
    {"meals_per_day": 7},
    {"snacks_per_day": 4, "snack_max_kcal": Decimal("100")},
])
def test_request_rejects_bad_meal_and_snack_settings(overrides: dict) -> None:
    with pytest.raises(ValidationError):
        make_request(**overrides)


def test_request_allows_snacks_without_explicit_kcal_limit() -> None:
    """Совместимость с простой анкетой: без лимита перекус получает 10% цели."""
    request = make_request(snacks_per_day=1)
    assert request.snack_max_kcal is None
    member = request.members[0]
    assert request.slot_kcal_target(member, "perekus") == member.kcal_target * Decimal("0.1")


def test_legacy_request_without_meal_settings_reads_as_three_meals() -> None:
    payload = make_request().model_dump(mode="json")
    for key in ("meals_per_day", "snacks_per_day", "snack_max_kcal"):
        payload.pop(key)
    restored = MenuRequest.model_validate(payload)
    assert restored.meals_per_day == 3
    assert restored.snacks_per_day == 0
    assert restored.snack_max_kcal is None
    assert restored.slot_count == 21


def test_profile_new_request_accepts_meal_settings(session) -> None:
    from app.services.contracts import FamilyProfile
    from app.services.profile.service import ProfileService

    service = ProfileService(session)
    service.save_profile(FamilyProfile(
        members=[{"id": "m1", "label": "Аня", "kcal_target": Decimal("3000")}],
        restrictions_answered=True,
        tools_answered=True,
    ))
    request = service.new_week_request(
        "2026-W50",
        meals_per_day=5,
        snacks_per_day=1,
        snack_max_kcal=Decimal("150"),
    )
    assert request.meals_per_day == 5
    assert request.snacks_per_day == 1
    assert request.snack_max_kcal == Decimal("150")
    assert request.slot_count == 42


def test_generate_five_meals_per_day_keeps_calories_and_slots() -> None:
    recipes: list[Recipe] = []
    for meal in ("zavtrak", "obed", "uzhin"):
        for _ in range(4):
            recipes.append(_recipe(len(recipes) + 1, meal, "600"))
    request = make_request(
        members=_MEMBERS_3000,
        meals_per_day=5,
        no_repeat_days=2,
        budget_kopecks=None,
        store_id=None,
    )
    result = generate(
        request=request,
        recipes=recipes,
        ingredients=_ingredients(),
        deadline_s=15,
        beam_width=16,
        max_candidates_per_meal=12,
    )
    assert result.status == "ready", result.reasons
    plan = result.plan
    assert plan is not None
    assert len(plan.entries) == 35
    assert len({(entry.day, entry.meal, entry.slot_index) for entry in plan.entries}) == 35
    assert all(sum(entry.day == day for entry in plan.entries) == 5 for day in range(7))
    assert sum(entry.meal == "priem" for entry in plan.entries) == 14
    assert validate_menu(plan, request).ok
    for day in range(7):
        kcal = sum(
            (portion.nutrients.kcal for entry in plan.entries if entry.day == day
             for portion in entry.portions or [] if portion.member_id == "m1"),
            Decimal(0),
        )
        assert abs(kcal - Decimal(3000)) <= Decimal(150)
    text = render_text(plan)
    html = render_html(plan)
    assert "Дополнительный приём 1" in text and "Дополнительный приём 2" in text
    assert "Дополнительный приём 1" in html and "Дополнительный приём 2" in html


def test_generate_snacks_respects_calorie_cap() -> None:
    recipes: list[Recipe] = []
    for meal in ("zavtrak", "obed", "uzhin"):
        for _ in range(2):
            recipes.append(_recipe(len(recipes) + 1, meal, "550"))
    snack_rules = PortionRules(min=Decimal("0.25"), max=Decimal("1"), step=Decimal("0.25"))
    for _ in range(2):
        recipes.append(_recipe(
            len(recipes) + 1, "perekus", "200", base_servings="1", portion_rules=snack_rules,
        ))
    request = make_request(
        members=[{"id": "m1", "label": "Аня", "kcal_target": 1800}],
        snacks_per_day=1,
        snack_max_kcal=Decimal("150"),
        no_repeat_days=2,
        budget_kopecks=None,
        store_id=None,
    )
    result = generate(
        request=request,
        recipes=recipes,
        ingredients=_ingredients(),
        deadline_s=15,
        beam_width=16,
        max_candidates_per_meal=12,
    )
    assert result.status == "ready", result.reasons
    plan = result.plan
    assert plan is not None
    assert len(plan.entries) == 28
    snacks = [entry for entry in plan.entries if entry.meal == "perekus"]
    assert len(snacks) == 7
    assert all(entry.slot_index == 0 for entry in snacks)
    assert all(
        portion.nutrients.kcal <= Decimal("150")
        for entry in snacks for portion in entry.portions or []
    )
    assert validate_menu(plan, request).ok
    for day in range(7):
        kcal = sum(
            (portion.nutrients.kcal for entry in plan.entries if entry.day == day
             for portion in entry.portions or [] if portion.member_id == "m1"),
            Decimal(0),
        )
        assert abs(kcal - Decimal(1800)) <= Decimal(90)
    assert "Перекус" in render_text(plan)
    assert "Перекус" in render_html(plan)

    portion = snacks[0].portions[0]
    portion.nutrients = portion.nutrients.model_copy(update={"kcal": Decimal("151")})
    issues = validate_menu(plan, request).issues
    assert any(
        issue.code == "snack_kcal_exceeded" and issue.member_id == "m1" for issue in issues
    )
