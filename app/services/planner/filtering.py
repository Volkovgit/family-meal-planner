"""Отбор рецептов для меню по ограничениям семьи; каталог их не применяет."""
from __future__ import annotations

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
from app.services.recipes.tool_kinds import EQUIPMENT, INVENTORY_TOOL_IDS, tool_kind
from app.services.shopping.requirements import units_convertible


def filter_recipes(
    recipes: list[Recipe], request: MenuRequest, ingredients: dict[int, Ingredient] | None = None,
) -> CandidateSet:
    """Чистый фильтр каталога по параметрам MenuRequest (04 §5).

    В CandidateSet попадают только approved; причины исключения — с кодами.
    Базовый инвентарь (нож, доска, мерная посуда и т.п.) доступен всегда и
    не требует выбора в анкете (E2E-01).
    """
    result = CandidateSet()
    requested_meals = set(request.meals)
    wants_snacks = request.snacks_per_day > 0
    explicit_snacks = any(SNACK_MEAL in recipe.meals for recipe in recipes)
    if wants_snacks:
        requested_meals.add(SNACK_MEAL)
    available_tools = set(request.available_tool_ids) | INVENTORY_TOOL_IDS
    excluded_ids = set(request.excluded_ingredient_ids) | set(request.menu_excluded_ingredient_ids)
    allergens = set(request.allergen_exclusions)
    disliked_by_slot = request.disliked_recipe_ids_by_slot
    legacy_disliked = set() if disliked_by_slot else set(request.disliked_recipe_ids)

    for recipe in recipes:
        reason = _exclusion_reason(
            recipe, requested_meals, available_tools, excluded_ids, allergens,
            request.diet, legacy_disliked, disliked_by_slot, ingredients,
        )
        if reason is not None:
            result.excluded.append(ExclusionReason(recipe_id=recipe.id, reason=reason))
            continue
        # Непроверенный состав опасен только для аллергенов и диеты:
        # точное исключение по ingredient_id проверено в _exclusion_reason.
        if request.allergen_exclusions or request.diet is not None:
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
        meals = (*request.meals, SNACK_MEAL) if wants_snacks else request.meals
        for meal in meals:
            if meal not in recipe.meals:
                continue
            if disliked_by_slot and recipe.id in (disliked_by_slot.get(meal) or ()):
                continue
            result.by_meal.setdefault(meal, []).append(recipe)

    if wants_snacks and not explicit_snacks:
        # Явных перекусов в каталоге нет — разрешаем уменьшенные порции
        # любых подходящих рецептов, иначе фича не работала бы без seed.
        snack_disliked = set(disliked_by_slot.get(SNACK_MEAL) or ())
        for recipe in recipes:
            if recipe.id in snack_disliked:
                continue
            reason = _exclusion_reason(
                recipe, set(recipe.meals), available_tools, excluded_ids, allergens,
                request.diet, legacy_disliked, {}, ingredients,
            )
            if reason is not None:
                continue
            if request.allergen_exclusions or request.diet is not None:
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
                    continue
            result.by_meal.setdefault(SNACK_MEAL, []).append(recipe)
    return result


def _exclusion_reason(
    recipe: Recipe,
    requested_meals: set[Meal],
    available_tools: set[str],
    excluded_ids: set[int],
    allergens: set[str],
    diet: str | None,
    disliked: set[int],
    disliked_by_slot: dict[FeedbackSlot, list[int]],
    ingredients: dict[int, Ingredient] | None,
) -> str | None:
    if recipe.is_demo:
        return "demo_recipe"
    if recipe.status != "approved":
        return "not_approved"
    if recipe.id in disliked:
        return "disliked"
    if disliked_by_slot and recipe.meals and all(
        recipe.id in (disliked_by_slot.get(meal) or ()) for meal in recipe.meals
    ):
        return "disliked"
    if not requested_meals.intersection(recipe.meals):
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
    if diet is not None and diet not in recipe.metadata.diet_tags:
        return f"diet:{diet}"
    missing = [
        t for t in recipe.tool_ids or []
        if t not in available_tools and tool_kind(t) == EQUIPMENT
    ]
    if missing:
        return f"tool_missing:{missing[0]}"
    if recipe.approval_issues():
        return "incomplete"
    return None
