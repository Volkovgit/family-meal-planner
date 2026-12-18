"""Тесты генератора меню (M3): порции, валидация, поиск, сервис."""
from __future__ import annotations

import time
from decimal import Decimal
from itertools import pairwise

import pytest

from app.services.contracts import (
    MenuDraft,
    OnHandItem,
    PortionRules,
    RecipeIngredient,
    RecipeMetadata,
    ScaleRules,
    Tool,
    WishIngredientMin,
    WishMustServe,
)
from app.services.planner.filtering import filter_recipes
from app.services.planner.portions import build_entry, portion_grid, scale_allowed
from app.services.planner.search import generate
from app.services.planner.validate import validate_menu
from tests.factories import (
    make_ingredient,
    make_observation,
    make_plan,
    make_recipe,
    make_request,
    make_snapshot,
)

MEMBERS = [
    {"id": "m1", "label": "Аня", "kcal_target": 1800},
    {"id": "m2", "label": "Борис", "kcal_target": 2400},
]
MEAL_KCAL = {"zavtrak": "450", "obed": "600", "uzhin": "450"}


def _catalog(meal_kcal: dict[str, str] | None = None) -> list:
    """3 scalable-рецепта на каждый приём с известными КБЖУ."""
    kcal = meal_kcal or MEAL_KCAL
    recipes = []
    rid = 1
    for meal, k in kcal.items():
        for n in range(3):
            recipes.append(
                make_recipe(
                    id=rid,
                    title=f"{meal}-{n}",
                    meal=meal,
                    kcal_per_portion=k,
                    ingredients=[RecipeIngredient(ingredient_id=1, quantity=Decimal("200"), unit="g")],
                )
            )
            rid += 1
    return recipes


def _ingredients() -> dict:
    return {1: make_ingredient()}


def _request(**kw) -> object:
    kw.setdefault("no_repeat_days", 3)
    kw.setdefault("members", MEMBERS)
    return make_request(**kw)


def _generate(recipes, request, prices=None, **kw):
    return generate(
        request=request,
        recipes=recipes,
        prices=prices or make_snapshot(),
        ingredients=_ingredients(),
        **kw,
    )


# --------------------------------------------------------------- portions


def test_portion_grid():
    recipe = make_recipe(
        portion_rules=PortionRules(min=Decimal("0.5"), max=Decimal("1.5"), step=Decimal("0.5")),
    )
    assert portion_grid(recipe) == [Decimal("0.5"), Decimal("1.0"), Decimal("1.5")]


def test_build_entry_scalable():
    recipe = make_recipe()  # base 4, 300 г/порция, 400 ккал/порция, 200 г ингредиента
    entry = build_entry(recipe, day=0, meal="zavtrak",
                        member_servings={"m1": Decimal("1.25"), "m2": Decimal("1.75")})
    assert entry.recipe_scale == Decimal("3.0") / 4
    assert entry.cooked_servings == Decimal("3.0")
    assert entry.unused_servings == Decimal("0")
    assert entry.ingredients[0].quantity == Decimal("200") * Decimal("0.75")
    by_member = {p.member_id: p for p in entry.portions}
    assert by_member["m1"].weight_g == Decimal("1.25") * 300
    assert by_member["m2"].weight_g == Decimal("1.75") * 300
    assert by_member["m1"].nutrients.kcal == Decimal("1.25") * 400


def test_build_entry_non_scalable_ceil():
    recipe = make_recipe(
        scale_rules=ScaleRules(scalable=False, min=Decimal("1"), max=Decimal("3"))
    )
    entry = build_entry(recipe, day=0, meal="zavtrak",
                        member_servings={"m1": Decimal("1.5"), "m2": Decimal("1.5")})
    # S=3, base=4 -> scale=ceil(0.75)=1, cooked=4, unused=1
    assert entry.recipe_scale == Decimal("1")
    assert entry.cooked_servings == Decimal("4")
    assert entry.unused_servings == Decimal("1")
    # остаток не идёт в калории: сумма порций — только съеденное
    assert sum(p.nutrients.kcal for p in entry.portions) == Decimal("3") * 400


def test_build_entry_scale_out_of_rules():
    recipe = make_recipe(
        scale_rules=ScaleRules(scalable=False, min=Decimal("1"), max=Decimal("2")),
        portion_rules=PortionRules(min=Decimal("1"), max=Decimal("6"), step=Decimal("1")),
    )
    with pytest.raises(ValueError, match="scale_rules"):
        build_entry(recipe, day=0, meal="zavtrak",
                    member_servings={"m1": Decimal("6"), "m2": Decimal("6")})


def test_scale_allowed():
    scalable = make_recipe()
    assert scale_allowed(scalable, Decimal("0.75"))
    assert not scale_allowed(scalable, Decimal("4"))
    whole = make_recipe(scale_rules=ScaleRules(scalable=False, min=Decimal("1"), max=Decimal("3")))
    assert scale_allowed(whole, Decimal("2"))
    assert not scale_allowed(whole, Decimal("1.5"))


# ----------------------------------------------------------------- поиск


def test_generate_ready_known_valid():
    request = _request()
    started = time.monotonic()
    result = _generate(_catalog(), request)
    elapsed = time.monotonic() - started
    assert result.status == "ready", result.reasons
    assert result.plan is not None
    assert {(entry.day, entry.meal) for entry in result.plan.entries} == {
        (day, meal) for day in range(7) for meal in request.meals
    }
    assert elapsed < 5.0
    plan = result.plan
    validation = validate_menu(plan, request)
    assert validation.ok, [i.model_dump() for i in validation.issues]
    # калории каждого участника каждый день в ±5%
    for day in range(7):
        for member in request.members:
            kcal = sum(
                p.nutrients.kcal
                for e in plan.entries if e.day == day
                for p in e.portions or [] if p.member_id == member.id
            )
            target = member.kcal_target
            assert abs(kcal - target) <= target * 5 / 100, (day, member.id, kcal)
    assert plan.basket_quote.total_kopecks is not None
    assert plan.basket_quote.total_kopecks <= request.budget_kopecks
    assert plan.basket_quote.budget_status == "within_budget"


def test_generate_deterministic():
    request = _request()
    first = _generate(_catalog(), request)
    second = _generate(_catalog(), request)
    assert first.status == second.status == "ready"
    assert first.plan is not None and second.plan is not None
    assert first.plan.provenance.input_hash == second.plan.provenance.input_hash

    def slots(plan):
        return [
            (
                e.recipe_id,
                e.recipe_scale,
                tuple((p.member_id, p.servings) for p in e.portions or []),
            )
            for e in plan.entries
        ]

    assert slots(first.plan) == slots(second.plan)


def test_generate_filters_missing_tool():
    recipes = _catalog()
    oven_recipe = make_recipe(id=100, title="Запеканка", meal="zavtrak",
                              kcal_per_portion="450", tools=["oven"])
    recipes.append(oven_recipe)
    request = _request(available_tool_ids=["stove", "pot"])  # без oven
    result = _generate(recipes, request)
    assert result.status == "ready"
    assert result.plan is not None
    assert 100 not in {e.recipe_id for e in result.plan.entries}


def test_individual_portions():
    result = _generate(_catalog(), _request())
    assert result.plan is not None
    recipes = {r.id: r for r in _catalog()}
    found_different = False
    for entry in result.plan.entries:
        by_member = {p.member_id: p for p in entry.portions or []}
        recipe = recipes[entry.recipe_id]
        for portion in by_member.values():
            assert portion.weight_g == portion.servings * recipe.portion_weight_g
        if by_member["m1"].servings != by_member["m2"].servings:
            found_different = True
    assert found_different, "участники с разными целями должны получать разные порции"


def test_non_scalable_recipe_in_menu():
    recipes = []
    rid = 1
    for meal, k in MEAL_KCAL.items():
        for _ in range(3):
            recipes.append(
                make_recipe(
                    id=rid, title=f"{meal}-whole", meal=meal, kcal_per_portion=k,
                    base_servings=Decimal("2"),
                    scale_rules=ScaleRules(scalable=False, min=Decimal("1"), max=Decimal("3")),
                )
            )
            rid += 1
    result = _generate(recipes, _request())
    assert result.status == "ready", result.reasons
    recipe_kcal = {recipe.id: recipe.nutrition.per_portion.kcal for recipe in recipes}
    assert result.plan is not None
    for entry in result.plan.entries:
        assert entry.recipe_scale == entry.recipe_scale.to_integral_value()
        assert entry.unused_servings is not None and entry.unused_servings >= 0
        eaten = sum(p.nutrients.kcal for p in entry.portions or [])
        cooked_kcal = entry.cooked_servings * recipe_kcal[entry.recipe_id]  # не используется для порций
        assert eaten <= cooked_kcal
    assert any(e.unused_servings > 0 for e in result.plan.entries)


def test_no_repeat_window():
    request = _request()  # no_repeat_days=3
    result = _generate(_catalog(), request)
    assert result.plan is not None
    days_by_recipe: dict[int, list[int]] = {}
    for entry in result.plan.entries:
        days_by_recipe.setdefault(entry.recipe_id, []).append(entry.day)
    for days in days_by_recipe.values():
        days.sort()
        for prev, cur in pairwise(days):
            assert cur - prev >= request.no_repeat_days


def _fixed_cost_catalog() -> list:
    """Каталог с фиксированной стоимостью недели: 3 одинаковых рецепта на
    приём, порция жёстко 1.25, оба участника с целью 1800."""
    recipes = []
    rid = 1
    for meal, k in MEAL_KCAL.items():
        for _ in range(3):
            recipes.append(
                make_recipe(
                    id=rid, title=f"{meal}-fixed", meal=meal, kcal_per_portion=k,
                    portion_rules=PortionRules(min=Decimal("1.25"), max=Decimal("1.25"),
                                               step=Decimal("0.25")),
                )
            )
            rid += 1
    return recipes


def _demo_catalog() -> list:
    return [
        recipe.model_copy(update={
            "id": recipe.id + 100,
            "source": recipe.source.model_copy(update={"source_id": f"demo-{recipe.id}"}),
        })
        for recipe in _fixed_cost_catalog()
    ]


def _fixed_request(**kw) -> object:
    members = [
        {"id": "m1", "label": "Аня", "kcal_target": 1800},
        {"id": "m2", "label": "Борис", "kcal_target": 1800},
    ]
    return make_request(members=members, no_repeat_days=3, **kw)


# неделя: 21 приём × scale 2.5/4 × 200 г = 2625 г -> 3 упаковки по 9999
FIXED_WEEK_TOTAL = 3 * 9999


def test_generate_within_budget():
    result = _generate(_fixed_cost_catalog(), _fixed_request(budget_kopecks=FIXED_WEEK_TOTAL))
    assert result.status == "ready", result.reasons
    assert result.plan is not None
    assert result.plan.basket_quote.total_kopecks == FIXED_WEEK_TOTAL
    assert result.plan.basket_quote.budget_status == "within_budget"
    assert result.plan.provenance.budget_search_attempted
    assert result.plan.provenance.budget_search_outcome == "found"
    assert result.plan.provenance.reserve_reason is None


def test_generate_budget_allowance_reserve():
    # B на копейку ниже стоимости: находится только за счёт резерва +15%
    result = _generate(
        _fixed_cost_catalog(), _fixed_request(budget_kopecks=FIXED_WEEK_TOTAL - 1)
    )
    assert result.status == "ready", result.reasons
    assert result.plan is not None
    quote = result.plan.basket_quote
    assert quote.budget_status == "within_allowance"
    assert quote.overrun_kopecks == 1
    assert quote.total_kopecks == FIXED_WEEK_TOTAL
    assert result.plan.provenance.budget_search_attempted
    assert result.plan.provenance.budget_search_outcome in {"not_found", "timed_out"}
    assert result.plan.provenance.reserve_reason
    from app.services.contracts import MenuPlan

    restored = MenuPlan.model_validate_json(result.plan.model_dump_json())
    assert restored.provenance.reserve_reason == result.plan.provenance.reserve_reason


def test_generate_impossible_budget():
    result = _generate(_fixed_cost_catalog(), _fixed_request(budget_kopecks=1))
    assert result.status != "ready"
    assert result.status == "no_solution_found"
    assert result.plan is None


def test_generate_needs_home_confirmation():
    request = _request(
        on_hand=[OnHandItem(ingredient_id=1, enough=True, confirmed_for_qty=None, unit="g")]
    )
    result = _generate(_catalog(), request)
    assert result.status == "needs_home_confirmation"
    assert result.plan is None
    assert result.draft is not None
    assert result.draft.quote is not None
    assert result.draft.quote.home_confirmation_pending
    assert len(result.draft.entries) == 21


def test_generate_needs_data_missing_price():
    prices = make_snapshot(observations=[])  # маппинг есть, цены нет
    result = _generate(_catalog(), _request(), prices=prices)
    assert result.status == "needs_data"
    assert result.plan is None
    assert result.draft is not None
    assert result.draft.quote is not None
    assert 1 in result.draft.quote.missing


def test_generate_timed_out():
    result = _generate(_catalog(), _request(), deadline_s=0.05)
    assert result.status == "timed_out"
    assert result.plan is None
    assert result.draft is not None  # частичное меню
    assert result.draft.validation is not None
    assert not result.draft.validation.ok
    assert any("21" in reason and "черновик" in reason for reason in result.reasons)


def test_generate_invalid_request():
    result = _generate(_catalog(), _request(restrictions_answered=False))
    assert result.status == "invalid_request"
    assert result.reasons


def test_generate_no_candidates():
    request = _request(allergen_exclusions=["глютен"])
    recipes = [
        make_recipe(id=r.id, title=r.title_ru, meal=r.metadata.primary_meal,
                    kcal_per_portion="450",
                    metadata={**r.metadata.model_dump(), "allergens": ["глютен"]})
        for r in _catalog()
    ]
    result = _generate(recipes, request)
    assert result.status == "no_solution_found"
    assert result.diagnostics


# ------------------------------------------------------------- валидация


def test_validate_empty_slot():
    request = _request()
    result = _generate(_catalog(), request)
    assert result.plan is not None
    draft = MenuDraft(
        request_snapshot=request,
        entries=result.plan.entries[:-1],
        recipe_snapshots=result.plan.recipe_snapshots,
        price_snapshot=result.plan.price_snapshot,
        quote=result.plan.basket_quote,
    )
    validation = validate_menu(draft, request)
    assert not validation.ok
    assert any(i.code == "empty_slot" for i in validation.issues)


def test_validate_kcal_out_of_range():
    request = _request()
    result = _generate(_catalog(), request)
    assert result.plan is not None
    plan = result.plan
    first = plan.entries[0]
    broken_portions = [
        p.model_copy(update={"nutrients": p.nutrients.model_copy(update={"kcal": p.nutrients.kcal * 2})})
        for p in first.portions or []
    ]
    broken = first.model_copy(update={"portions": broken_portions})
    entries = [broken, *plan.entries[1:]]
    plan2 = plan.model_copy(update={"entries": entries})
    validation = validate_menu(plan2, request)
    assert not validation.ok
    assert any(i.code == "kcal_out_of_range" for i in validation.issues)


def test_validate_tool_missing():
    request = _request(available_tool_ids=["stove"])  # без pot
    result = _generate(_catalog(), _request())
    assert result.plan is not None
    validation = validate_menu(result.plan, request)
    assert not validation.ok
    assert any(i.code == "tool_missing" for i in validation.issues)


def test_validate_repeat_window():
    request = _request()
    plan = make_plan(request)  # один и тот же рецепт во всех 21 слотах
    validation = validate_menu(plan, request)
    assert not validation.ok
    assert any(i.code == "repeat_window" for i in validation.issues)


def test_validate_repeat_window_history():
    request = _request()
    result = _generate(_catalog(), request)
    assert result.plan is not None
    plan = result.plan
    used_id = plan.entries[0].recipe_id
    assert used_id is not None
    validation = validate_menu(plan, request, history_recipe_ids={-1: [str(used_id)]})
    assert not validation.ok
    assert any(i.code == "repeat_window" for i in validation.issues)


def test_validate_budget_exceeded():
    request = _request()
    plan = make_plan(request)
    over = plan.basket_quote.model_copy(update={"budget_status": "over_limit"})
    plan2 = plan.model_copy(update={"basket_quote": over})
    validation = validate_menu(plan2, request)
    assert not validation.ok
    assert any(i.code == "budget_exceeded" for i in validation.issues)


def test_validate_home_unconfirmed():
    request = _request()
    plan = make_plan(request)
    pending = plan.basket_quote.model_copy(update={"home_confirmation_pending": True})
    plan2 = plan.model_copy(update={"basket_quote": pending})
    validation = validate_menu(plan2, request)
    assert not validation.ok
    assert any(i.code == "home_unconfirmed" for i in validation.issues)


def test_validate_price_missing():
    request = _request()
    plan = make_plan(request)
    missing = plan.basket_quote.model_copy(
        update={"missing": [7], "total_kopecks": None, "budget_status": "unknown"}
    )
    plan2 = plan.model_copy(update={"basket_quote": missing})
    validation = validate_menu(plan2, request)
    assert not validation.ok
    assert any(i.code == "price_missing" for i in validation.issues)


# --------------------------------------------------------------- сервис


def test_planner_service_roundtrip(session):
    from app.services.planner.service import PlannerService
    from app.services.prices.service import PricesService
    from app.services.profile.service import ProfileService
    from app.services.recipes.service import CatalogService
    from tests.factories import make_store

    catalog = CatalogService(session)
    catalog.add_ingredient(make_ingredient())
    for tool_id in ("stove", "pot"):
        catalog.add_tool(Tool(id=tool_id, name=tool_id, kind="appliance"))
    for recipe in _catalog():
        catalog.add_recipe(recipe)

    prices = PricesService(session)
    prices.save_store(make_store())
    prices.add_observation(make_observation())
    prices.propose_mapping(1, 1, "100")
    prices.confirm_mapping(1, 1, "100")

    profile_service = ProfileService(session)
    profile_service.save_profile(
        __import__("app.services.contracts", fromlist=["FamilyProfile"]).FamilyProfile(
            members=MEMBERS,
            restrictions_answered=True,
            tools_answered=True,
            available_tool_ids=["stove", "pot"],
            store_id=1,
            no_repeat_days=3,
        )
    )
    profile_service.save_week_request(_request())

    planner = PlannerService(session)
    result = planner.generate_for_week("2026-W50", deadline_s=25.0)
    assert result.status == "ready", result.reasons

    plan_id = planner.save_plan(result)
    active = planner.get_active_plan("2026-W50")
    assert active is not None
    assert active.week_key == "2026-W50"

    # повторное принятие: прежний активный -> superseded, одна активная ревизия
    result2 = planner.generate_for_week("2026-W50", deadline_s=25.0)
    assert result2.status == "ready"
    planner.save_plan(result2)
    rows = session.execute(
        __import__("sqlalchemy").text("SELECT state, is_active FROM plans ORDER BY id")
    ).all()
    assert rows[0] == ("superseded", 0)
    assert rows[1] == ("accepted", 1)

    # только ready можно принять
    draft_result = planner.generate_for_week("2026-W50", deadline_s=0.01)
    assert draft_result.status == "timed_out"
    with pytest.raises(ValueError, match="ready"):
        planner.save_plan(draft_result)

    # конфликт версий анкеты
    with pytest.raises(ValueError, match="версий"):
        planner.save_plan(result, expected_request_version=999)
    assert plan_id


def test_generate_exact_allowance_boundary():
    # floor(26085 × 1.15) = 29997; one kopeck less budget excludes this basket.
    accepted = _generate(_fixed_cost_catalog(), _fixed_request(budget_kopecks=26085))
    assert accepted.status == "ready"
    assert accepted.plan.basket_quote.total_kopecks == accepted.plan.basket_quote.limit_kopecks
    rejected = _generate(_fixed_cost_catalog(), _fixed_request(budget_kopecks=26084))
    assert rejected.status == "no_solution_found"


def test_generate_pinned_recipe_survives_candidate_limit():
    recipes = _fixed_cost_catalog()
    pinned = make_recipe(id=100, meal="zavtrak", kcal_per_portion="450")
    recipes.extend(
        make_recipe(id=100 + index, meal="zavtrak", kcal_per_portion="450")
        for index in range(30)
    )
    request = _fixed_request(wishes=[WishMustServe(recipe_id=pinned.id, day=2, meal="zavtrak")])
    result = _generate(recipes, request)
    assert result.status == "ready", result.reasons
    entry = next(entry for entry in result.plan.entries if entry.day == 2 and entry.meal == "zavtrak")
    assert entry.recipe_id == 100


def test_generate_ingredient_wish_guides_search():
    recipes = _fixed_cost_catalog()
    recipes.append(make_recipe(
        id=100, meal="zavtrak", kcal_per_portion="450",
        ingredients=[RecipeIngredient(ingredient_id=2, quantity=Decimal("200"), unit="g")],
    ))
    request = _fixed_request(wishes=[
        WishIngredientMin(ingredient_group="фрукты", times=3, meal="zavtrak"),
    ])
    prices = make_snapshot()
    prices.mappings.append(prices.mappings[0].model_copy(update={"ingredient_id": 2}))
    ingredients_map = {1: make_ingredient(), 2: make_ingredient(id=2, name="Яблоки", department="фрукты")}
    # Сигнатура generate(): (request, recipes, ingredients, prices=None, ...).
    # Цены необязательны, поэтому их нельзя ставить третьим позиционным аргументом.
    result = generate(request, recipes, ingredients_map, prices)
    assert result.status == "ready", result.reasons
    assert sum(entry.recipe_id == 100 for entry in result.plan.entries) == 3


@pytest.mark.parametrize("minutes", [None, 600])
def test_generate_ready_with_long_or_unknown_cooking_time(minutes):
    recipes = _fixed_cost_catalog()
    for recipe in recipes:
        recipe.metadata.total_min = minutes
        recipe.metadata.active_min = minutes
    request = _fixed_request()
    result = _generate(recipes, request, beam_width=1)
    assert result.status == "ready", result.reasons
    assert result.plan is not None
    assert len(result.plan.entries) == 21
    assert all(entry.total_min == minutes and entry.active_min == minutes
               for entry in result.plan.entries)
    assert validate_menu(result.plan, request).ok
    for entry in result.plan.entries:
        entry.total_min = 1 if minutes is None else None
        entry.active_min = 1 if minutes is None else None
    assert validate_menu(result.plan, request).ok


def test_generate_rejects_repeat_capacity_before_search():
    recipes = _fixed_cost_catalog()[:-2]
    request = _fixed_request()
    before = request.model_dump_json()
    result = _generate(recipes, request)
    assert result.status == "no_solution_found"
    assert result.plan is None
    assert result.draft is not None
    assert result.draft.entries == []
    assert result.diagnostics["week_feasibility"] == "impossible"
    assert result.diagnostics["day_1_uzhin_recipe_ids"] == "7"
    assert any("Ужин, дни 1–3" in reason and "доступно 1" in reason and "нужно 3" in reason
               for reason in result.reasons)
    assert result.draft.provenance is not None
    assert not result.draft.provenance.budget_search_attempted
    assert request.model_dump_json() == before


def test_generate_keeps_calorie_capacity_for_later_days():
    recipes = [
        make_recipe(id=1, meal="zavtrak", kcal_per_portion="450", base_servings=Decimal(1)),
        make_recipe(id=2, meal="zavtrak", kcal_per_portion="250", base_servings=Decimal(1)),
        make_recipe(id=3, meal="obed", kcal_per_portion="600", base_servings=Decimal(1)),
        make_recipe(id=4, meal="obed", kcal_per_portion="300", base_servings=Decimal(1)),
        *[
            make_recipe(
                id=recipe_id, meal="uzhin", kcal_per_portion="450",
                base_servings=Decimal(1),
                portion_rules=PortionRules(
                    min=Decimal("1.25"), max=Decimal("1.25"), step=Decimal("0.25"),
                ),
            )
            for recipe_id in (5, 6)
        ],
    ]
    request = _request(
        members=[{"id": "m1", "label": "Аня", "kcal_target": 1800}],
        no_repeat_days=2,
    )
    result = _generate(recipes, request, beam_width=1)
    assert result.status == "ready", result.reasons
    assert result.plan is not None
    assert len(result.plan.entries) == 21
    assert all(sum(entry.day == day for entry in result.plan.entries) == 3 for day in range(7))
    assert validate_menu(result.plan, request).ok
    for day in range(7):
        ids = {entry.recipe_id for entry in result.plan.entries if entry.day == day}
        assert not {1, 3} <= ids
        assert not {2, 4} <= ids


def test_generate_rejects_calorie_capacity_across_repeat_window():
    recipes = [
        make_recipe(
            id=index + 1, meal=meal, kcal_per_portion=str(kcal),
            base_servings=Decimal(1),
            portion_rules=PortionRules(min=Decimal("1"), max=Decimal("1"),
                                       step=Decimal("0.25")),
        )
        for index, (meal, kcal) in enumerate([
            ("zavtrak", 500), ("zavtrak", 300),
            ("obed", 800), ("obed", 400),
            ("uzhin", 600), ("uzhin", 600),
        ])
    ]
    request = _request(
        members=[{"id": "m1", "label": "Аня", "kcal_target": 1800}],
        no_repeat_days=2,
    )
    result = _generate(recipes, request)
    assert result.status == "no_solution_found"
    assert result.diagnostics["week_feasibility"] == "impossible"
    assert any("3200 ккал" in reason and "3420" in reason for reason in result.reasons)


def test_three_day_calorie_bound_explains_boris_daily_target():
    recipes = [
        make_recipe(
            id=index + 1, meal=meal, kcal_per_portion=str(kcal),
            base_servings=Decimal(1),
            portion_rules=PortionRules(min=Decimal(1), max=Decimal(1), step=Decimal("0.25")),
        )
        for index, (meal, kcal) in enumerate([
            ("zavtrak", 600), ("zavtrak", 600), ("zavtrak", 600),
            ("obed", 800), ("obed", 800), ("obed", 800),
            ("uzhin", 744), ("uzhin", 744), ("uzhin", 743),
        ])
    ]
    request = _request(members=[{"id": "boris", "label": "Борис", "kcal_target": 2400}])
    result = _generate(recipes, request)
    assert result.status == "no_solution_found"
    assert result.diagnostics["week_feasibility"] == "impossible"
    assert any(
        "Дни 1–3, Борис" in reason
        and "2400 ккал/день" in reason
        and "окно 3 дн." in reason
        and "суммарная цель 7200 ккал" in reason
        and "минимум 6840 ккал (−5%)" in reason
        and "Доступный максимум за это окно" in reason
        and "6431 ккал" in reason
        for reason in result.reasons
    )


def test_cooking_time_does_not_change_selected_recipes():
    recipes = _fixed_cost_catalog()
    recipes.append(make_recipe(
        id=100, meal="zavtrak", kcal_per_portion="450",
        portion_rules=PortionRules(min=Decimal("1.25"), max=Decimal("1.25"),
                                   step=Decimal("0.25")),
    ))
    request = _fixed_request()
    original = _generate(recipes, request, beam_width=1)
    assert original.status == "ready", original.reasons
    assert original.plan is not None
    selected_ids = {entry.recipe_id for entry in original.plan.entries}
    for recipe in recipes:
        recipe.metadata.total_min = 600 if recipe.id in selected_ids else None
        recipe.metadata.active_min = 600 if recipe.id in selected_ids else None
    changed = _generate(recipes, request, beam_width=1)
    assert changed.status == "ready", changed.reasons
    assert changed.plan is not None
    assert [
        (entry.day, entry.meal, entry.recipe_id, entry.portions)
        for entry in changed.plan.entries
    ] == [
        (entry.day, entry.meal, entry.recipe_id, entry.portions)
        for entry in original.plan.entries
    ]


@pytest.mark.parametrize("distractor", ["low_calorie", "joint_scale"])
def test_candidate_limit_keeps_recipes_with_usable_family_portions(distractor):
    recipes = _fixed_cost_catalog()
    usable_ids = {recipe.id for recipe in recipes}
    for meal_index, (meal, kcal) in enumerate(MEAL_KCAL.items()):
        for index in range(5):
            recipes.append(make_recipe(
                id=100 + meal_index * 5 + index, meal=meal,
                kcal_per_portion="100" if distractor == "low_calorie" else kcal,
                base_servings=Decimal(1),
                portion_rules=PortionRules(
                    min=Decimal("1.25"), max=Decimal("1.25"), step=Decimal("0.25"),
                ),
                scale_rules=ScaleRules(scalable=True, min=Decimal("0.25"), max=Decimal(3))
                if distractor == "low_calorie"
                else ScaleRules(scalable=False, min=Decimal(1), max=Decimal(1)),
            ))
    request = _fixed_request()
    result = _generate(recipes, request, max_candidates_per_meal=3)
    assert result.status == "ready", result.reasons
    assert result.plan is not None
    assert len(result.plan.entries) == 21
    assert {entry.recipe_id for entry in result.plan.entries} <= usable_ids
    assert validate_menu(result.plan, request).ok


def test_generate_mixed_catalog_uses_only_real_recipes():
    real = _fixed_cost_catalog()
    result = _generate([*_demo_catalog(), *real], _fixed_request())
    assert result.status == "ready", result.reasons
    assert result.plan is not None
    assert {entry.recipe_id for entry in result.plan.entries} <= {recipe.id for recipe in real}
    assert all(not snap.recipe.is_demo for snap in result.plan.recipe_snapshots)
    assert result.diagnostics["excluded_demo_recipe"] == "9"
    assert validate_menu(result.plan, result.plan.request_snapshot).ok


def test_generate_demo_only_catalog_does_not_return_ready_menu():
    result = _generate(_demo_catalog(), _fixed_request())
    assert result.status == "no_solution_found"
    assert result.plan is None
    assert result.diagnostics["candidates_total"] == "0"
    assert result.diagnostics["excluded_demo_recipe"] == "9"
    assert any("демонстрационные рецепты не участвуют в расчёте" in reason
               for reason in result.reasons)


def test_desired_products_rank_recipes_without_becoming_a_requirement():
    recipes = _fixed_cost_catalog()
    preferred = [recipe.model_copy(deep=True, update={
        "id": recipe.id + 100,
        "ingredients": [RecipeIngredient(ingredient_id=2, quantity=Decimal(200), unit="g")],
    }) for recipe in recipes]
    request = _fixed_request(budget_kopecks=None, store_id=None, desired_ingredient_ids=[2])
    ingredients = {1: make_ingredient(), 2: make_ingredient(id=2, name="Рис")}
    result = generate(
        request, [*recipes, *preferred], ingredients,
        max_candidates_per_meal=3, beam_width=1,
    )
    assert result.status == "ready", result.reasons
    assert {entry.recipe_id for entry in result.plan.entries} <= {recipe.id for recipe in preferred}
    unavailable = generate(request, recipes, ingredients, beam_width=1)
    assert unavailable.status == "ready", unavailable.reasons
    assert validate_menu(unavailable.plan, request).ok


def test_period_exclusions_override_desired_products_and_validate_replacement():
    recipes = _fixed_cost_catalog()
    forbidden = [recipe.model_copy(deep=True, update={
        "id": recipe.id + 100,
        "ingredients": [RecipeIngredient(ingredient_id=2, quantity=Decimal(200), unit="g")],
    }) for recipe in recipes]
    request = _fixed_request(
        budget_kopecks=None, store_id=None, menu_excluded_ingredient_ids=[2], desired_ingredient_ids=[2],
    )
    ingredients = {
        1: make_ingredient(composition_reviewed=True),
        2: make_ingredient(id=2, name="Треска", aliases=["рыба"], composition_reviewed=True),
    }
    result = generate(request, [*recipes, *forbidden], ingredients, beam_width=1)
    assert result.status == "ready", result.reasons
    assert {entry.recipe_id for entry in result.plan.entries} <= {recipe.id for recipe in recipes}
    assert result.plan.excluded_ingredients[2].aliases == ["рыба"]
    incompatible = result.plan.model_copy(deep=True)
    incompatible.request_snapshot.menu_excluded_ingredient_ids = [1]
    validation = validate_menu(incompatible, incompatible.request_snapshot)
    assert not validation.ok
    assert any(issue.code == "excluded_ingredient" for issue in validation.issues)


# ------------------------------------ точные исключения при непроверенном составе


def _recipe_with(*ingredient_ids: int, **kw):
    return make_recipe(
        ingredients=[
            RecipeIngredient(ingredient_id=ingredient_id, quantity=Decimal("100"), unit="g")
            for ingredient_id in ingredient_ids
        ],
        **kw,
    )


def _composition_issues(validation):
    """Предупреждения «состав не проверен» по слотам (неблокирующие для поиска)."""
    return [
        issue for issue in validation.issues
        if issue.code == "ingredient_data_missing"
        and "состав ингредиентов не проверен" in issue.message
    ]


def test_exact_exclusion_ignores_unreviewed_composition():
    # Рецепт с исключённым продуктом уходит по точному id, состав не проверяется.
    blocked = _recipe_with(1, id=1, title="С исключённым продуктом")
    safe = _recipe_with(2, id=2, title="Без исключённого продукта")
    request = _request(excluded_ingredient_ids=[1])
    ingredients = {1: make_ingredient(1), 2: make_ingredient(2, name="Рис")}
    result = filter_recipes([blocked, safe], request, ingredients)
    assert [reason.reason for reason in result.excluded] == ["excluded_ingredient:1"]
    assert result.by_meal["zavtrak"] == [safe]

    # Валидация не требует проверенного состава при одних точных исключениях.
    plan = make_plan(make_request(excluded_ingredient_ids=[99]))
    validation = validate_menu(plan, plan.request_snapshot)
    assert _composition_issues(validation) == []


def test_allergen_still_requires_reviewed_composition():
    recipe = _recipe_with(1, id=1, title="Без данных о составе")
    request = _request(allergen_exclusions=["milk"])
    result = filter_recipes([recipe], request, {1: make_ingredient(1)})
    assert len(result.excluded) == 1
    assert result.excluded[0].reason == "composition_unknown:1"

    plan = make_plan(make_request(allergen_exclusions=["milk"]))
    validation = validate_menu(plan, plan.request_snapshot)
    assert _composition_issues(validation)


def test_diet_still_requires_reviewed_composition():
    recipe = _recipe_with(
        1, id=1, title="Веган без проверенного состава",
        metadata=RecipeMetadata(
            primary_meal="zavtrak", meal_types=["zavtrak"], total_min=30, diet_tags=["vegan"],
        ),
    )
    request = _request(diet="vegan")
    result = filter_recipes([recipe], request, {1: make_ingredient(1)})
    assert len(result.excluded) == 1
    assert result.excluded[0].reason == "composition_unknown:1"

    plan = make_plan(make_request(diet="vegan"))
    validation = validate_menu(plan, plan.request_snapshot)
    assert _composition_issues(validation)


def test_exact_exclusion_wins_over_allergen_uncertainty():
    # Точный запрет приоритетнее аллергенной неопределённости.
    recipe = _recipe_with(1, id=1, title="С исключённым продуктом")
    request = _request(excluded_ingredient_ids=[1], allergen_exclusions=["milk"])
    result = filter_recipes([recipe], request, {1: make_ingredient(1)})
    assert len(result.excluded) == 1
    assert result.excluded[0].reason == "excluded_ingredient:1"
