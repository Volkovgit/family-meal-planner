"""Отбор рецептов для меню по ограничениям семьи; каталог их не применяет."""
from __future__ import annotations

from app.services.contracts import CandidateSet, ExclusionReason, Ingredient, Meal, MenuRequest, Recipe
from app.services.recipes.tool_kinds import EQUIPMENT, INVENTORY_TOOL_IDS, tool_kind


def filter_recipes(
    recipes: list[Recipe], request: MenuRequest, ingredients: dict[int, Ingredient] | None = None,
) -> CandidateSet:
    """Чистый фильтр каталога по параметрам MenuRequest (04 §5).

    В CandidateSet попадают только approved; причины исключения — с кодами.
    Базовый инвентарь (нож, доска, мерная посуда и т.п.) доступен всегда и
    не требует выбора в анкете (E2E-01).
    """
    result = CandidateSet()
    requested_meals = set(request.slot_roles)
    available_tools = set(request.available_tool_ids) | INVENTORY_TOOL_IDS
    excluded_ids = set(request.excluded_ingredient_ids) | set(request.menu_excluded_ingredient_ids)
    allergens = set(request.allergen_exclusions)
    disliked = set(request.disliked_recipe_ids)

    for recipe in recipes:
        reason = _exclusion_reason(
            recipe, requested_meals, available_tools, excluded_ids, allergens,
            request.diet, disliked,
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
        for meal in request.slot_roles:
            if recipe.supports_meal(meal):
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
) -> str | None:
    if recipe.is_demo:
        return "demo_recipe"
    if recipe.status != "approved":
        return "not_approved"
    if recipe.id in disliked:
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
