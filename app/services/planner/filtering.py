"""Отбор рецептов для меню по ограничениям семьи; каталог их не применяет."""
from __future__ import annotations

from typing import cast

from app.services.contracts import (
    SNACK_MEAL,
    CandidateSet,
    ExclusionReason,
    FeedbackSlot,
    Ingredient,
    Meal,
    MenuRequest,
    Recipe,
)
from app.services.diets import diet_matches, parse_diet
from app.services.planner.affordability import estimate_cost
from app.services.planner.preferences import is_oven_recipe, is_spicy
from app.services.recipes.tool_kinds import EQUIPMENT, INVENTORY_TOOL_IDS, tool_kind
from app.services.shopping.requirements import units_convertible


def filter_recipes(
    recipes: list[Recipe], request: MenuRequest, ingredients: dict[int, Ingredient] | None = None,
) -> CandidateSet:
    """Чистый фильтр каталога по параметрам MenuRequest (04 §5).

    В CandidateSet попадают только approved; причины исключения — с кодами.
    Базовый инвентарь (нож, доска, мерная посуда и т.п.) доступен всегда и
    не требует выбора в анкете (E2E-01). Режим `budget_mode == "economy"`
    дополнительно исключает «дорогие» рецепты по эвристике `affordability`
    (без цен); при `"any"` поведение не меняется.

    P2-02: «Без духовки» (`avoid_oven`) и «Без острых блюд» (`exclude_spicy`)
    — явные ограничения пресетов и исключают блюдо с кодами `oven_required`
    и `spicy`. Мягкие предпочтения (`max_total_min`, `difficulty`,
    `cook_servings`, `prefer_light`) здесь не применяются: они лишь меняют
    вес отбора кандидатов в `search` и не могут опустошить каталог.

    P1-05: диета сравнивается через `diets.diet_matches` — русская строка
    («вегетарианская», «без глютена») нормализуется к тегу каталога, веган
    подходит вегетарианцу. Диета по дням (`по пятницам`) контрактом не
    поддерживается и не блокирует каталог молча (предупреждение — в
    `quick.py` и `/candidates`); неизвестная строка по-прежнему требует
    точного тега.
    """
    result = CandidateSet()
    requested_meals = set(request.slot_roles)
    wants_snacks = request.snacks_per_day > 0 or SNACK_MEAL in requested_meals
    explicit_snacks = any(SNACK_MEAL in recipe.meals for recipe in recipes)
    if wants_snacks:
        requested_meals.add(SNACK_MEAL)
    available_tools = set(request.available_tool_ids) | INVENTORY_TOOL_IDS
    excluded_ids = set(request.excluded_ingredient_ids) | set(request.menu_excluded_ingredient_ids)
    allergens = set(request.allergen_exclusions)
    disliked_by_slot = request.disliked_recipe_ids_by_slot
    legacy_disliked = set() if disliked_by_slot else set(request.disliked_recipe_ids)
    economy = request.budget_mode == "economy"
    # P1-05: известная диета или неизвестная строка — активное ограничение;
    # пустая строка и «диета по дням» фильтр молча не применяют.
    diet_active = parse_diet(request.diet).active

    for recipe in recipes:
        reason = _exclusion_reason(
            recipe, requested_meals, available_tools, excluded_ids, allergens,
            request.diet, legacy_disliked,
            disliked_by_slot=disliked_by_slot,
            avoid_oven=request.avoid_oven, exclude_spicy=request.exclude_spicy,
            ingredients=ingredients,
        )
        if reason is not None:
            result.excluded.append(ExclusionReason(recipe_id=recipe.id, reason=reason))
            continue
        if economy:
            estimate = estimate_cost(recipe, ingredients)
            if estimate.is_expensive:
                result.excluded.append(ExclusionReason(
                    recipe_id=recipe.id, reason="budget_tier",
                ))
                continue
        # Непроверенный состав опасен только для аллергенов и диеты:
        # точное исключение по ingredient_id проверено в _exclusion_reason.
        # P1-05: диета по дням не применяется — не блокировать весь каталог
        # молча из-за непроверенного состава.
        if request.allergen_exclusions or diet_active:
            unsafe = None
            for item in recipe.ingredients:
                ingredient = ingredients.get(item.ingredient_id) if ingredients is not None else None
                if ingredient is None or not ingredient.composition_reviewed:
                    unsafe = f"composition_unknown:{item.ingredient_id}"
                    break
                hit = allergens.intersection(ingredient.allergens)
                if hit:
                    unsafe = f"allergen:{sorted(hit)[0]}"
                    break
            if unsafe is not None:
                result.excluded.append(ExclusionReason(recipe_id=recipe.id, reason=unsafe))
                continue
        for meal in request.slot_roles:
            if meal == SNACK_MEAL:
                if explicit_snacks:
                    if SNACK_MEAL not in recipe.meals:
                        continue
                elif not recipe.supports_meal(SNACK_MEAL):
                    continue
            elif not recipe.supports_meal(meal):
                continue
            if disliked_by_slot and recipe.id in (
                disliked_by_slot.get(cast(FeedbackSlot, meal)) or ()
            ):
                continue
            result.by_meal.setdefault(meal, []).append(recipe)
    return result


def _exclusion_reason(
    recipe: Recipe,
    requested_meals: set[Meal],
    available_tools: set[str],
    excluded_ids: set[int],
    allergens: set[str],
    diet: str | None,
    disliked: set[int],
    *,
    disliked_by_slot: dict[FeedbackSlot, list[int]] | None = None,
    avoid_oven: bool = False,
    exclude_spicy: bool = False,
    ingredients: dict[int, Ingredient] | None = None,
) -> str | None:
    if recipe.is_demo:
        return "demo_recipe"
    if recipe.status != "approved":
        return "not_approved"
    if recipe.id in disliked:
        return "disliked"
    if disliked_by_slot and recipe.meals and all(
        recipe.id in (disliked_by_slot.get(cast(FeedbackSlot, meal)) or ())
        for meal in recipe.meals
    ):
        return "disliked"
    if not any(recipe.supports_meal(meal) for meal in requested_meals):
        return "meal_mismatch"
    hit = allergens.intersection(recipe.metadata.allergens)
    if hit:
        return f"allergen:{sorted(hit)[0]}"
    recipe_ing_ids = {i.ingredient_id for i in recipe.ingredients}
    hit_ids = excluded_ids.intersection(recipe_ing_ids)
    if hit_ids:
        return f"excluded_ingredient:{min(hit_ids)}"
    if ingredients is not None:
        for item in sorted(recipe.ingredients, key=lambda item: item.ingredient_id):
            ingredient = ingredients.get(item.ingredient_id)
            if ingredient is not None and not units_convertible(ingredient, item.unit):
                return f"unit_missing:{item.ingredient_id}"
    # P1-05: диета нормализуется (`вегетарианская` → `vegetarian`, веган
    # подходит вегетарианцу). Пустая диета и диета по дням (`parse_diet`
    # честно отказывает в `quick.py` и `/candidates`) каталог не блокируют
    # молча; неизвестная строка по-прежнему требует точного тега.
    if not diet_matches(recipe.metadata.diet_tags, diet):
        return f"diet:{parse_diet(diet).value or diet}"
    if avoid_oven and is_oven_recipe(recipe):
        return "oven_required"
    if exclude_spicy and is_spicy(recipe, ingredients):
        return "spicy"
    missing = [
        t for t in recipe.tool_ids or []
        if t not in available_tools and tool_kind(t) == EQUIPMENT
    ]
    if missing:
        return f"tool_missing:{missing[0]}"
    if recipe.approval_issues():
        return "incomplete"
    return None
