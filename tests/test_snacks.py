"""Перекусы: динамические слоты, калории, пул рецептов и замена."""
from __future__ import annotations

from datetime import date
from decimal import Decimal

import pytest
from sqlalchemy.orm import Session

from app.services.contracts import (
    SNACK_MEAL,
    Member,
    MenuDraft,
    MenuEntry,
    RecipeIngredient,
    RecipeMetadata,
    Tool,
)
from app.services.planner.filtering import filter_recipes
from app.services.planner.quick import generate_quick_menu
from app.services.planner.search import generate
from app.services.planner.service import PlannerService
from app.services.planner.validate import validate_menu
from app.services.recipes.service import CatalogService
from tests.factories import make_ingredient, make_plan, make_recipe, make_request

MEMBERS = [
    {"id": "m1", "label": "Аня", "kcal_target": 1800},
    {"id": "m2", "label": "Борис", "kcal_target": 2400},
]
INGREDIENTS = {1: make_ingredient()}


def _catalog(
    per_meal: int = 4, snacks: int = 0, snack_kcal: str = "200",
) -> list:
    """Основные рецепты по приёмам и, если нужно, явные перекусы."""
    recipes = []
    recipe_id = 1
    for meal in ("zavtrak", "obed", "uzhin"):
        for _ in range(per_meal):
            recipes.append(make_recipe(
                id=recipe_id, title=f"{meal}-{recipe_id}", meal=meal,
                ingredients=[
                    RecipeIngredient(ingredient_id=1, quantity=Decimal("200"), unit="g")
                ],
            ))
            recipe_id += 1
    for _ in range(snacks):
        recipes.append(make_recipe(
            id=recipe_id, title=f"snack-{recipe_id}", meal=SNACK_MEAL,
            kcal_per_portion=snack_kcal,
            ingredients=[
                RecipeIngredient(ingredient_id=1, quantity=Decimal("100"), unit="g")
            ],
        ))
        recipe_id += 1
    return recipes


def _request(snacks: int, no_repeat_days: int = 4):
    return make_request(
        members=MEMBERS, snacks_per_day=snacks, no_repeat_days=no_repeat_days,
    )


def _generate(recipes, request):
    return generate(
        request=request, recipes=recipes, ingredients=INGREDIENTS,
        prices=None, deadline_s=30,
    )


def _day_kcal(plan, member_id: str, day: int) -> Decimal:
    return sum(
        (
            portion.nutrients.kcal
            for entry in plan.entries if entry.day == day
            for portion in entry.portions or [] if portion.member_id == member_id
        ),
        Decimal(0),
    )


# --------------------------------------------------------------- contracts


def test_slot_specs_and_counts_for_snacks() -> None:
    week = make_request(snacks_per_day=2)
    assert week.slots_per_day == 5
    assert week.slot_count == 35
    assert week.slot_specs == (
        ("zavtrak", 0), ("obed", 0), ("uzhin", 0), ("perekus", 0), ("perekus", 1),
    )
    month = make_request(
        week_key="2026-12-01-P31", snacks_per_day=2,
        start_date="2026-12-01", duration_days=31,
    )
    assert month.slot_count == 155
    assert month.slot_specs[-2:] == (("perekus", 0), ("perekus", 1))


def test_snacks_reject_out_of_range() -> None:
    with pytest.raises(ValueError):
        make_request(snacks_per_day=4)
    with pytest.raises(ValueError):
        make_request(snacks_per_day=-1)


def test_snack_meal_is_not_in_legacy_meals_and_recipe_fallback() -> None:
    from app.services.contracts import ALL_MEALS, MAIN_MEALS, MEALS

    assert MEALS == MAIN_MEALS == ("zavtrak", "obed", "uzhin")
    assert ALL_MEALS[-1] == SNACK_MEAL
    assert tuple(make_recipe(metadata=RecipeMetadata()).meals) == MAIN_MEALS


# --------------------------------------------------------------- generation


@pytest.mark.parametrize("snacks", [1, 2])
def test_plan_contains_snacks_and_keeps_daily_calories(snacks: int) -> None:
    recipes = _catalog(per_meal=4, snacks=snacks * 4)
    request = _request(snacks, no_repeat_days=4)
    result = _generate(recipes, request)
    assert result.status == "ready", result.reasons
    assert result.plan is not None
    plan = result.plan
    snack_entries = [entry for entry in plan.entries if entry.meal == SNACK_MEAL]
    assert len(snack_entries) == request.duration_days * snacks
    assert {entry.meal_index for entry in snack_entries} == set(range(snacks))
    assert plan.request_snapshot.slot_count == request.slot_count

    for day in range(request.duration_days):
        same_day = [entry.recipe_id for entry in plan.entries if entry.day == day]
        assert len(same_day) == len(set(same_day)), "рецепт повторяется в один день"
        for member in request.members:
            total = _day_kcal(plan, member.id, day)
            assert abs(total - member.kcal_target) <= member.kcal_target * 5 / 100


def test_legacy_json_without_snack_fields_reads_defaults() -> None:
    request = make_request()
    payload = request.model_dump(mode="json")
    payload.pop("snacks_per_day")
    restored = request.__class__.model_validate(payload)
    assert restored.snacks_per_day == 0
    assert restored.slot_count == 21
    entry_payload = make_plan(request).entries[0].model_dump(mode="json")
    entry_payload.pop("meal_index")
    assert MenuEntry.model_validate(entry_payload).meal_index == 0


def test_31_days_with_one_snack_uses_capacity_check() -> None:
    import time

    request = make_request(
        members=MEMBERS, snacks_per_day=1, no_repeat_days=4,
        week_key="2026-12-01-P31", start_date="2026-12-01", duration_days=31,
    )
    started = time.monotonic()
    result = _generate(_catalog(per_meal=8, snacks=3), request)
    assert time.monotonic() - started < 5
    assert result.status == "no_solution_found"
    assert result.diagnostics["week_feasibility"] == "impossible"
    assert any("Перекус" in reason for reason in result.reasons)


def test_three_snacks_keep_full_candidate_pool() -> None:
    recipes = _catalog(per_meal=4, snacks=12)
    request = _request(3, no_repeat_days=4)
    result = _generate(recipes, request)
    assert result.status == "ready", result.reasons
    assert result.plan is not None
    assert len(result.plan.entries) == 42
    snack_entries = [entry for entry in result.plan.entries if entry.meal == SNACK_MEAL]
    assert len(snack_entries) == 21
    assert {entry.meal_index for entry in snack_entries} == {0, 1, 2}
    for day in range(request.duration_days):
        assert len({
            entry.recipe_id for entry in result.plan.entries if entry.day == day
        }) == 6


def test_zero_snacks_keeps_legacy_slots() -> None:
    request = _request(0, no_repeat_days=2)
    assert request.slot_count == 21
    month = make_request(
        week_key="2026-12-01-P31", start_date="2026-12-01", duration_days=31,
    )
    assert month.slot_count == 93
    assert month.slots_per_day == 3
    recipes = _catalog(per_meal=3)
    result = _generate(recipes, request)
    assert result.status == "ready", result.reasons
    assert result.plan is not None
    assert len(result.plan.entries) == 21
    assert all(entry.meal != SNACK_MEAL for entry in result.plan.entries)


def test_zero_snack_pdf_has_no_snack_labels(tmp_path) -> None:
    import pymupdf

    from app.services.report import render_pdf

    plan = make_plan(make_request())
    path = render_pdf(plan, tmp_path / "week.pdf")
    text = "".join(page.get_text() for page in pymupdf.open(path))
    assert "Перекус" not in text
    assert "Завтрак" in text


# --------------------------------------------------------------- filtering


def test_explicit_snack_pool_is_used() -> None:
    recipes = _catalog(per_meal=4, snacks=4)
    request = _request(1)
    candidates = filter_recipes(recipes, request, INGREDIENTS)
    snack_ids = {recipe.id for recipe in candidates.by_meal[SNACK_MEAL]}
    assert snack_ids == {recipe.id for recipe in recipes if SNACK_MEAL in recipe.meals}
    result = _generate(recipes, request)
    assert result.status == "ready", result.reasons
    assert result.plan is not None
    explicit = {recipe.id for recipe in recipes if SNACK_MEAL in recipe.meals}
    assert all(
        entry.recipe_id in explicit
        for entry in result.plan.entries if entry.meal == SNACK_MEAL
    )


def test_missing_explicit_snacks_fall_back_to_catalog() -> None:
    recipes = _catalog(per_meal=3)
    request = _request(1, no_repeat_days=2)
    candidates = filter_recipes(recipes, request, INGREDIENTS)
    assert {recipe.id for recipe in candidates.by_meal[SNACK_MEAL]} == {
        recipe.id for recipe in recipes
    }
    result = _generate(recipes, request)
    assert result.status == "ready", result.reasons
    assert result.plan is not None
    assert any(entry.meal == SNACK_MEAL for entry in result.plan.entries)


# --------------------------------------------------------------- validation


def test_validator_requires_each_snack_slot() -> None:
    request = _request(2)
    plan = make_plan(request)
    draft = MenuDraft(
        request_snapshot=request,
        entries=[
            entry for entry in plan.entries
            if not (entry.meal == SNACK_MEAL and entry.meal_index == 0)
        ],
    )
    result = validate_menu(draft, request)
    empty = [issue for issue in result.issues if issue.code == "empty_slot"]
    assert any(
        issue.meal == SNACK_MEAL and "Перекус 1" in issue.message and "День" in issue.message
        for issue in empty
    )
    assert all("слот день" not in issue.message.casefold() for issue in empty)


def test_validator_catches_duplicate_slot_key() -> None:
    request = _request(1)
    plan = make_plan(request)
    snack = next(entry for entry in plan.entries if entry.meal == SNACK_MEAL)
    entries = [*plan.entries, snack.model_copy()]
    draft = MenuDraft.model_construct(
        request_snapshot=request, entries=entries, recipe_snapshots=plan.recipe_snapshots,
        excluded_ingredients={},
    )
    result = validate_menu(draft, request)
    assert any(issue.code == "duplicate_slot" for issue in result.issues)


def test_snack_entry_meal_index_is_preserved() -> None:
    request = _request(1)
    plan = make_plan(request)
    snack = next(entry for entry in plan.entries if entry.meal == SNACK_MEAL)
    assert isinstance(snack, MenuEntry)
    assert snack.meal == SNACK_MEAL
    assert snack.meal_index == 0


def test_fallback_snack_replacement_keeps_daily_calories(session: Session) -> None:
    catalog = CatalogService(session)
    for tool_id in ("stove", "pot"):
        catalog.add_tool(Tool(id=tool_id, name=tool_id, kind="appliance"))
    catalog.add_ingredient(make_ingredient(composition_reviewed=True))
    stored = [catalog.add_recipe(recipe) for recipe in _catalog(per_meal=6)]
    members = [Member(id="m1", label="Аня", kcal_target=Decimal(1800))]
    generation = generate_quick_menu(
        session, members=members, excluded_ingredient_ids=[], duration_days=7,
        start_date=date(2026, 12, 7), snacks_per_day=1,
    )
    assert generation.result.status == "ready", generation.result.reasons
    assert generation.plan_id is not None
    planner = PlannerService(session)
    plan = planner.get_document(generation.plan_id)
    assert plan.request_snapshot.snacks_per_day == 1
    used_near = {entry.recipe_id for entry in plan.entries if entry.day < 4}
    replacement = next(recipe for recipe in stored if recipe.id not in used_near)
    result = planner.replace_entry(
        generation.plan_id, 0, SNACK_MEAL, replacement.id,
        {"m1": Decimal("1")}, meal_index=0,
    )
    assert result.status == "ready", result.reasons
    assert result.plan is not None
    for day in range(7):
        total = _day_kcal(result.plan, "m1", day)
        assert abs(total - Decimal(1800)) <= Decimal(90), (day, total)
    new_id = planner.save_plan(result)
    active = planner.get_active_plan(plan.request_snapshot.week_key)
    assert new_id > generation.plan_id
    assert active is not None and active.revision > plan.revision


def test_replacement_uses_snack_meal_index(session: Session) -> None:
    catalog = CatalogService(session)
    for tool_id in ("stove", "pot"):
        catalog.add_tool(Tool(id=tool_id, name=tool_id, kind="appliance"))
    catalog.add_ingredient(make_ingredient(composition_reviewed=True))
    stored = [catalog.add_recipe(recipe) for recipe in _catalog(per_meal=4, snacks=5)]
    members = [Member(id="m1", label="Аня", kcal_target=Decimal(1800))]
    generation = generate_quick_menu(
        session, members=members, excluded_ingredient_ids=[], duration_days=7,
        start_date=date(2026, 12, 7), snacks_per_day=1,
    )
    assert generation.result.status == "ready", generation.result.reasons
    assert generation.plan_id is not None

    planner = PlannerService(session)
    plan = planner.get_document(generation.plan_id)
    used_near = {entry.recipe_id for entry in plan.entries if entry.day < 4}
    snack_recipes = [recipe for recipe in stored if SNACK_MEAL in recipe.meals]
    replacement = next(recipe for recipe in snack_recipes if recipe.id not in used_near)
    result = planner.replace_entry(
        generation.plan_id, 0, SNACK_MEAL, replacement.id,
        {"m1": Decimal("1")}, meal_index=0,
    )
    assert result.plan is not None, result.reasons
    replaced = next(
        entry for entry in result.plan.entries
        if entry.day == 0 and entry.meal == SNACK_MEAL and entry.meal_index == 0
    )
    assert replaced.recipe_id == replacement.id
