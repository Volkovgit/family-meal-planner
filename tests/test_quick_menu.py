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
    RecipeMetadata,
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


def _seed_allergen_catalog(
    session: Session, *, breakfast_allergens: list[list[str]] | None = None,
) -> None:
    """Каталог, где у каждого продукта свой аллерген (молоко/орехи/без)."""
    catalog = CatalogService(session)
    for tool_id in ("stove", "pot"):
        catalog.add_tool(Tool(id=tool_id, name=tool_id, kind="appliance"))
    recipe_id = 1
    full_allergens = [["milk"], ["milk"], ["tree_nuts"], ["tree_nuts"], [], [], [], []]
    allergens_by_meal = {
        "zavtrak": breakfast_allergens if breakfast_allergens is not None else full_allergens,
        "obed": full_allergens,
        "uzhin": full_allergens,
    }
    for meal, kcal in MEAL_KCAL.items():
        for allergens in allergens_by_meal[meal]:
            ingredient = make_ingredient(
                id=recipe_id, name=f"Продукт {recipe_id}", composition_reviewed=True,
                allergens=list(allergens),
            )
            catalog.add_ingredient(ingredient)
            metadata = RecipeMetadata(
                primary_meal=meal, meal_types=[meal], total_min=30, active_min=15,
                allergens=list(allergens),
            )
            catalog.add_recipe(_recipe(recipe_id, meal, kcal, ingredient.id, metadata=metadata))
            recipe_id += 1


def _recipe(recipe_id: int, meal: str, kcal: str, ingredient_id: int,
            metadata: RecipeMetadata | None = None,
            tools: tuple[str, ...] = ("stove", "pot")) -> Recipe:
    recipe = make_recipe(
        id=recipe_id,
        title=f"{meal}-{recipe_id}",
        meal=meal,
        kcal_per_portion=kcal,
        ingredients=[RecipeIngredient(
            ingredient_id=ingredient_id, quantity=Decimal("200"), unit="g",
        )],
        tools=tools,
    )
    if metadata is None:
        return recipe
    return recipe.model_copy(update={"metadata": metadata})


def test_quick_menu_merges_profile_and_form_exclusions(session: Session) -> None:
    _seed_catalog(session)
    ProfileService(session).save_profile(FamilyProfile(
        members=MEMBERS, restrictions_answered=True, tools_answered=True,
        available_tool_ids=["stove", "pot"], excluded_ingredient_ids=[1],
    ))

    generation = generate_quick_menu(
        session, members=MEMBERS, excluded_ingredient_ids=[2],
        duration_days=7, start_date=START,
    )

    assert generation.result.status == "ready", generation.result.reasons
    assert generation.result.plan is not None
    request = generation.result.plan.request_snapshot
    assert request.excluded_ingredient_ids == [1, 2]
    used = {
        item.ingredient_id
        for entry in generation.result.plan.entries for item in entry.ingredients
    }
    assert 1 not in used
    assert 2 not in used


def test_quick_menu_applies_profile_allergens_normalized(session: Session) -> None:
    _seed_allergen_catalog(session)
    ProfileService(session).save_profile(FamilyProfile(
        members=MEMBERS, restrictions_answered=True, tools_answered=True,
        available_tool_ids=["stove", "pot"], allergen_exclusions=["орехи", "молоко", "лактоза"],
    ))

    generation = generate_quick_menu(
        session, members=MEMBERS, excluded_ingredient_ids=[],
        duration_days=7, start_date=START,
    )

    assert generation.result.status == "ready", generation.result.reasons
    assert generation.result.plan is not None
    request = generation.result.plan.request_snapshot
    assert request.allergen_exclusions == ["tree_nuts", "milk"]
    used_ingredients = {
        item.ingredient_id
        for entry in generation.result.plan.entries for item in entry.ingredients
    }
    # Ингредиенты 1–4 содержат milk/tree_nuts — в меню их нет.
    assert used_ingredients.isdisjoint({1, 2, 3, 4})


def test_quick_menu_relaxes_repeat_window_when_catalog_is_short(session: Session) -> None:
    """P06: в простом потоке окно 4 не должно оставлять пустой черновик."""
    _seed_allergen_catalog(
        session,
        breakfast_allergens=[
            ["milk"], ["milk"], ["tree_nuts"], ["tree_nuts"], [], [],
        ],
    )
    ProfileService(session).save_profile(FamilyProfile(
        members=MEMBERS, restrictions_answered=True, tools_answered=True,
        available_tool_ids=["stove", "pot"], allergen_exclusions=["молоко", "орехи"],
        no_repeat_days=4,
    ))

    strict = generate_quick_menu(
        session, members=MEMBERS, excluded_ingredient_ids=[],
        duration_days=7, start_date=START,
    )
    assert strict.result.status == "no_solution_found"
    assert strict.result.plan is None
    strict_request = ProfileService(session).get_week_request("2026-W50")
    assert strict_request is not None
    assert strict_request[0].no_repeat_days == 4

    relaxed = generate_quick_menu(
        session, members=MEMBERS, excluded_ingredient_ids=[],
        duration_days=7, start_date=START, relax_no_repeat=True,
    )

    assert relaxed.result.status == "ready", relaxed.result.reasons
    assert relaxed.result.plan is not None
    assert relaxed.plan_id is not None
    snapshot = relaxed.result.plan.request_snapshot
    assert snapshot.no_repeat_days == 2
    assert len(relaxed.result.plan.entries) == 21
    assert {entry.day for entry in relaxed.result.plan.entries} == set(range(7))
    stored = ProfileService(session).get_week_request("2026-W50")
    assert stored is not None
    assert stored[0].no_repeat_days == 2


def _seed_mixed_cost_catalog(session: Session) -> None:
    """Каталог, где на каждый приём есть дорогие (орехи/сыр) и дешёвые (крупа/картофель) рецепты."""
    catalog = CatalogService(session)
    for tool_id in ("stove", "pot"):
        catalog.add_tool(Tool(id=tool_id, name=tool_id, kind="appliance"))
    recipe_id = 1
    meals_and_kcal = list(MEAL_KCAL.items())
    products = [
        ("Овсяные хлопья", "бакалея", False),
        ("Картофель", "овощи-фрукты", False),
        ("Яйца", "молочные-яйца", False),
        ("Куриное филе", "мясо-рыба", False),
        ("Миндаль нарезанный лепестками", "продукты", True),
        ("Сыр чеддер тёртый", "молочные-яйца", True),
        ("Фарш говяжий 15% жира", "мясо-птица", True),
        ("Лосось копчёный", "рыба", True),
        ("Мука пшеничная", "бакалея", False),
        ("Крупа гречневая", "бакалея", False),
        ("Морковь", "овощи-фрукты", False),
        ("Масло растительное", "бакалея", False),
    ]
    for meal, kcal in meals_and_kcal:
        for name, department, _expensive in products:
            ingredient = make_ingredient(
                id=recipe_id, name=f"{name} {recipe_id}", department=department,
                composition_reviewed=True,
            )
            catalog.add_ingredient(ingredient)
            metadata = RecipeMetadata(
                primary_meal=meal, meal_types=[meal], total_min=30, active_min=15,
                tags=["дорогое блюдо"] if _expensive else ["простое блюдо"],
            )
            catalog.add_recipe(_recipe(recipe_id, meal, kcal, ingredient.id, metadata=metadata))
            recipe_id += 1


def _recipe_expensive_flags(session: Session) -> dict[int, bool]:
    catalog = CatalogService(session)
    ingredients = {item.id: item for item in catalog.list_ingredients()}
    from app.services.planner.affordability import is_expensive_recipe

    return {
        recipe.id: is_expensive_recipe(recipe, ingredients)
        for recipe in catalog.list_recipes(status="approved")
    }


def test_quick_menu_economy_mode_avoids_expensive_recipes(session: Session) -> None:
    """P2-01: «эконом» сохраняется в снимке и исключает дорогие блюда."""
    _seed_mixed_cost_catalog(session)
    flags = _recipe_expensive_flags(session)

    generation = generate_quick_menu(
        session, members=MEMBERS, excluded_ingredient_ids=[],
        duration_days=7, start_date=START, budget_mode="economy",
    )

    assert generation.result.status == "ready", generation.result.reasons
    assert generation.result.plan is not None
    request = generation.result.plan.request_snapshot
    assert request.budget_mode == "economy"
    assert generation.result.diagnostics.get("budget_mode") == "economy"
    assert int(generation.result.diagnostics.get("excluded_budget_tier", "0")) > 0
    used = {entry.recipe_id for entry in generation.result.plan.entries}
    assert used
    assert not any(flags[recipe_id] for recipe_id in used)


def test_quick_menu_any_mode_allows_expensive_recipes(session: Session) -> None:
    """Без «эконом» поведение прежнее: дорогие рецепты доступны."""
    _seed_mixed_cost_catalog(session)
    flags = _recipe_expensive_flags(session)

    generation = generate_quick_menu(
        session, members=MEMBERS, excluded_ingredient_ids=[],
        duration_days=7, start_date=START,
    )

    assert generation.result.status == "ready", generation.result.reasons
    assert generation.result.plan is not None
    assert generation.result.plan.request_snapshot.budget_mode == "any"
    assert "excluded_budget_tier" not in generation.result.diagnostics
    assert any(flags.values())


def test_quick_menu_keeps_unknown_profile_allergen_and_reports_it(session: Session) -> None:
    _seed_catalog(session)
    ProfileService(session).save_profile(FamilyProfile(
        members=MEMBERS, restrictions_answered=True, tools_answered=True,
        available_tool_ids=["stove", "pot"], allergen_exclusions=["киви"],
    ))

    generation = generate_quick_menu(
        session, members=MEMBERS, excluded_ingredient_ids=[],
        duration_days=7, start_date=START,
    )

    assert generation.result.status == "ready", generation.result.reasons
    assert generation.result.plan is not None
    assert generation.result.plan.request_snapshot.allergen_exclusions == ["киви"]
    assert generation.result.diagnostics.get("unresolved_allergens") == "киви"


def _seed_diet_catalog(session: Session, *, vegetarian_meal: str) -> None:
    """Каталог, где вегетарианские рецепты только у одного приёма или у всех."""
    catalog = CatalogService(session)
    for tool_id in ("stove", "pot"):
        catalog.add_tool(Tool(id=tool_id, name=tool_id, kind="appliance"))
    recipe_id = 1
    for meal, kcal in MEAL_KCAL.items():
        for _recipe_index in range(_RECIPES_PER_MEAL):
            ingredient = make_ingredient(
                id=recipe_id, name=f"Продукт {recipe_id}", composition_reviewed=True,
            )
            catalog.add_ingredient(ingredient)
            tags = ["vegetarian"] if vegetarian_meal in {meal, "all"} else []
            metadata = RecipeMetadata(
                primary_meal=meal, meal_types=[meal], total_min=30, active_min=15,
                diet_tags=tags,
            )
            catalog.add_recipe(_recipe(recipe_id, meal, kcal, ingredient.id, metadata=metadata))
            recipe_id += 1


def test_quick_menu_normalizes_profile_diet(session: Session) -> None:
    """P1-05: «вегетарианская» из профиля сохраняется кодом `vegetarian`."""
    _seed_diet_catalog(session, vegetarian_meal="all")
    ProfileService(session).save_profile(FamilyProfile(
        members=MEMBERS, restrictions_answered=True, tools_answered=True,
        available_tool_ids=["stove", "pot"], diet="вегетарианская",
    ))

    generation = generate_quick_menu(
        session, members=MEMBERS, excluded_ingredient_ids=[],
        duration_days=7, start_date=START,
    )

    assert generation.result.status == "ready", generation.result.reasons
    assert generation.result.plan is not None
    assert generation.result.plan.request_snapshot.diet == "vegetarian"
    assert "diet_warning" not in generation.result.diagnostics
    assert "excluded_diet" not in generation.result.diagnostics


def test_quick_menu_diet_filters_recipes_not_matching_tag(session: Session) -> None:
    """P1-05: диета из профиля отсекает рецепты без нужного тега, а не всё меню."""
    _seed_diet_catalog(session, vegetarian_meal="zavtrak")
    ProfileService(session).save_profile(FamilyProfile(
        members=MEMBERS, restrictions_answered=True, tools_answered=True,
        available_tool_ids=["stove", "pot"], diet="вегетарианская",
    ))

    generation = generate_quick_menu(
        session, members=MEMBERS, excluded_ingredient_ids=[],
        duration_days=7, start_date=START,
    )

    assert generation.result.status == "no_solution_found"
    assert any("Нет подходящих рецептов на обед" in reason for reason in generation.result.reasons)
    assert any("Диета по дням не поддерживается" in reason for reason in generation.result.reasons) is False


def test_quick_menu_reports_diet_by_day_without_blocking(session: Session) -> None:
    """P1-05: «вегетарианская по пятницам» — предупреждение, а не блокировка всего."""
    _seed_catalog(session)
    ProfileService(session).save_profile(FamilyProfile(
        members=MEMBERS, restrictions_answered=True, tools_answered=True,
        available_tool_ids=["stove", "pot"], diet="вегетарианская по пятницам",
    ))

    generation = generate_quick_menu(
        session, members=MEMBERS, excluded_ingredient_ids=[],
        duration_days=7, start_date=START,
    )

    assert generation.result.status == "ready", generation.result.reasons
    assert generation.result.plan is not None
    assert generation.result.plan.request_snapshot.diet is None
    warning = generation.result.diagnostics.get("diet_warning", "")
    assert "Диета по дням не поддерживается" in warning


def _seed_timed_catalog(session: Session, *, total_min: int, steps: int = 5) -> None:
    """Каталог с одинаковым временем готовки: 8 рецептов на приём."""
    catalog = CatalogService(session)
    for tool_id in ("stove", "pot"):
        catalog.add_tool(Tool(id=tool_id, name=tool_id, kind="appliance"))
    recipe_id = 1
    for meal, kcal in MEAL_KCAL.items():
        for _ in range(_RECIPES_PER_MEAL):
            ingredient = make_ingredient(
                id=recipe_id, name=f"Продукт {recipe_id}", composition_reviewed=True,
            )
            catalog.add_ingredient(ingredient)
            metadata = RecipeMetadata(
                primary_meal=meal, meal_types=[meal], total_min=total_min, active_min=15,
            )
            recipe = make_recipe(
                id=recipe_id, title=f"{meal}-{recipe_id}", meal=meal, kcal_per_portion=kcal,
                ingredients=[RecipeIngredient(
                    ingredient_id=ingredient.id, quantity=Decimal("200"), unit="g",
                )],
                tools=("stove", "pot"), metadata=metadata,
                steps=[f"Шаг {index}" for index in range(steps)],
            )
            catalog.add_recipe(recipe)
            recipe_id += 1


def test_quick_menu_extended_defaults_keep_previous_generation(session: Session) -> None:
    """P2-02: пустые поля расширенной анкеты сохраняют прежнюю генерацию."""
    _seed_catalog(session)
    generation = generate_quick_menu(
        session, members=MEMBERS, excluded_ingredient_ids=[],
        duration_days=7, start_date=START,
    )
    assert generation.result.status == "ready", generation.result.reasons
    assert generation.result.plan is not None
    request = generation.result.plan.request_snapshot
    assert request.max_total_min is None
    assert request.difficulty is None
    assert request.cook_servings is None
    assert not request.exclude_spicy and not request.prefer_light and not request.avoid_oven
    assert "soft_preferences_relaxed" not in generation.result.diagnostics


def test_quick_menu_stores_extended_fields_in_snapshot(session: Session) -> None:
    """P2-02: расширенные поля анкеты сохраняются в снимке запроса."""
    _seed_timed_catalog(session, total_min=20)
    generation = generate_quick_menu(
        session, members=MEMBERS, excluded_ingredient_ids=[],
        duration_days=7, start_date=START,
        max_total_min=30, difficulty="easy", cook_servings=4,
        prefer_light=True,
    )
    assert generation.result.status == "ready", generation.result.reasons
    assert generation.result.plan is not None
    request = generation.result.plan.request_snapshot
    assert request.max_total_min == 30
    assert request.difficulty == "easy"
    assert request.cook_servings == 4
    assert request.prefer_light is True
    assert generation.result.diagnostics.get("soft_time_fitting") == "24"
    assert generation.result.diagnostics.get("soft_difficulty_fitting") == "24"
    # В синтетическом каталоге не все блюда «лёгкие» — меню собрано, пометка честная.
    assert generation.result.diagnostics.get("soft_light_fitting") is not None


def test_quick_menu_fully_matching_soft_preferences_not_marked_relaxed(
    session: Session,
) -> None:
    """P2-02: если все кандидаты соответствуют мягким предпочтениям — пометки нет."""
    _seed_timed_catalog(session, total_min=20)
    generation = generate_quick_menu(
        session, members=MEMBERS, excluded_ingredient_ids=[],
        duration_days=7, start_date=START,
        max_total_min=30, difficulty="easy",
    )
    assert generation.result.status == "ready", generation.result.reasons
    assert "soft_preferences_relaxed" not in generation.result.diagnostics


def test_quick_menu_soft_time_preference_does_not_block_when_no_fast_recipes(
    session: Session,
) -> None:
    """P2-02: если до 30 минут рецептов нет, меню всё равно собирается с пометкой."""
    _seed_timed_catalog(session, total_min=60, steps=9)
    generation = generate_quick_menu(
        session, members=MEMBERS, excluded_ingredient_ids=[],
        duration_days=7, start_date=START, max_total_min=30,
    )
    assert generation.result.status == "ready", generation.result.reasons
    assert generation.result.plan is not None
    assert generation.result.diagnostics.get("soft_time_fitting") == "0"
    assert generation.result.diagnostics.get("soft_preferences_relaxed")


def test_quick_menu_soft_difficulty_preference_does_not_block(session: Session) -> None:
    """P2-02: «только простые блюда» — мягкое предпочтение, не жёсткий фильтр."""
    _seed_timed_catalog(session, total_min=60, steps=9)
    generation = generate_quick_menu(
        session, members=MEMBERS, excluded_ingredient_ids=[],
        duration_days=7, start_date=START, difficulty="easy",
    )
    assert generation.result.status == "ready", generation.result.reasons
    assert generation.result.diagnostics.get("soft_difficulty_fitting") == "0"
    assert generation.result.diagnostics.get("soft_preferences_relaxed")


def test_quick_menu_without_oven_excludes_oven_recipes(session: Session) -> None:
    """P2-02: «Без духовки» — явное ограничение: блюда с духовкой не попадают в меню."""
    catalog = CatalogService(session)
    for tool_id in ("stove", "pot", "oven"):
        catalog.add_tool(Tool(id=tool_id, name=tool_id, kind="appliance"))
    recipe_id = 1
    for meal, kcal in MEAL_KCAL.items():
        for index in range(_RECIPES_PER_MEAL):
            ingredient = make_ingredient(
                id=recipe_id, name=f"Продукт {recipe_id}", composition_reviewed=True,
            )
            catalog.add_ingredient(ingredient)
            tools = ("oven",) if index % 2 == 0 else ("stove", "pot")
            catalog.add_recipe(_recipe(recipe_id, meal, kcal, ingredient.id, tools=tools))
            recipe_id += 1
    generation = generate_quick_menu(
        session, members=MEMBERS, excluded_ingredient_ids=[],
        duration_days=7, start_date=START, avoid_oven=True,
    )
    assert generation.result.status == "ready", generation.result.reasons
    assert generation.result.plan is not None
    assert generation.result.plan.request_snapshot.avoid_oven is True
    assert int(generation.result.diagnostics.get("excluded_oven_required", "0")) > 0
    used = {entry.recipe_id for entry in generation.result.plan.entries}
    oven_ids = {
        recipe.id for recipe in catalog.list_recipes(status="approved")
        if "oven" in (recipe.tool_ids or [])
    }
    assert used.isdisjoint(oven_ids)


def test_quick_generation_releases_lock_and_survives_concurrent_write(
    session_factory, monkeypatch,
) -> None:
    """Долгий расчёт не держит write-lock и переживает чужой коммит (database is locked)."""
    import threading

    import app.services.planner.quick as quick_module
    from app.db.session import session_scope
    from app.services.feedback import FeedbackService

    with session_scope(session_factory) as setup:
        _seed_catalog(setup)
    started = threading.Event()
    release = threading.Event()
    real_generate = quick_module.generate

    def slow_generate(*args, **kwargs):
        started.set()
        assert release.wait(5)
        return real_generate(*args, **kwargs)

    monkeypatch.setattr(quick_module, "generate", slow_generate)
    results: list = []
    errors: list[Exception] = []

    def run() -> None:
        try:
            with session_scope(session_factory) as own:
                results.append(generate_quick_menu(
                    own, members=MEMBERS, excluded_ingredient_ids=[],
                    duration_days=7, start_date=START,
                ))
        except Exception as exc:
            errors.append(exc)

    thread = threading.Thread(target=run)
    thread.start()
    try:
        assert started.wait(5)
        # Пока идёт расчёт, другой запрос пишет в ту же БД.
        with session_scope(session_factory) as other:
            FeedbackService(other).set_verdict("concurrent-writer", 2, "like")
    finally:
        release.set()
        thread.join(15)
    assert not thread.is_alive()
    assert errors == []
    assert len(results) == 1
    assert results[0].result.status == "ready", results[0].result.reasons
