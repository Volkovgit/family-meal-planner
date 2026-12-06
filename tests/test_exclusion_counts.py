"""Сообщение о нехватке рецептов считает причины по конкретному приёму (E2E-01)."""
from __future__ import annotations

from app.services.contracts import Recipe, RecipeMetadata
from app.services.planner.filtering import filter_recipes
from app.services.planner.search import _meal_exclusion_counts, generate
from tests.factories import make_ingredient, make_recipe, make_request


def test_counts_relate_to_meal_not_whole_catalog() -> None:
    breakfast_blocked = [
        make_recipe(id=index, title=f"Завтрак {index}", meal="zavtrak",
                    metadata=RecipeMetadata(primary_meal="zavtrak", meal_types=["zavtrak"],
                                            total_min=20))
        for index in range(1, 6)
    ]
    lunch_ok = [
        make_recipe(id=100 + index, title=f"Обед {index}", meal="obed",
                    metadata=RecipeMetadata(primary_meal="obed", meal_types=["obed"],
                                            total_min=30))
        for index in range(1, 3)
    ]
    request = make_request(available_tool_ids=["stove", "pot"], meals=["zavtrak", "obed", "uzhin"])
    # Все рецепты завтрака требуют духовку, которой нет в выборе.
    breakfast_blocked = [
        recipe.model_copy(update={"tool_ids": ["oven"]}) for recipe in breakfast_blocked
    ]
    candidates = filter_recipes([*breakfast_blocked, *lunch_ok], request)
    counts = _meal_exclusion_counts(candidates, [*breakfast_blocked, *lunch_ok], "zavtrak")
    assert counts["tool_missing"] == 5
    assert _meal_exclusion_counts(candidates, [*breakfast_blocked, *lunch_ok], "obed") == {}


def test_no_solution_message_reports_breakfast_only_count() -> None:
    breakfast_blocked = [
        make_recipe(id=index, title=f"Завтрак {index}", meal="zavtrak",
                    tool_ids=["oven", "knife"],
                    metadata=RecipeMetadata(primary_meal="zavtrak", meal_types=["zavtrak"],
                                            total_min=20))
        for index in range(1, 8)
    ]
    lunch_ok = [
        make_recipe(id=100 + index, title=f"Обед {index}", meal="obed", tools=["stove", "pot"],
                    metadata=RecipeMetadata(primary_meal="obed", meal_types=["obed"],
                                            total_min=30))
        for index in range(1, 3)
    ]
    request = make_request(available_tool_ids=["stove", "pot"], meals=["zavtrak", "obed", "uzhin"])
    result = generate(
        request=request,
        recipes=[*breakfast_blocked, *lunch_ok],
        ingredients={1: make_ingredient()},
    )
    assert result.status == "no_solution_found"
    message = next(reason for reason in result.reasons if "Нет подходящих рецептов" in reason)
    assert "на завтрак" in message
    # Семь блокированных рецептов завтрака, а не весь каталог с обедами.
    assert "нет нужной кухонной техники — 7" in message


def test_recipe_meals_filter_counts_only_matching_meal() -> None:
    recipe_breakfast: Recipe = make_recipe(id=1, meal="zavtrak",
                                           metadata=RecipeMetadata(meal_types=["zavtrak"]))
    recipe_dinner: Recipe = make_recipe(id=2, meal="uzhin",
                                        metadata=RecipeMetadata(meal_types=["uzhin"]))
    request = make_request(available_tool_ids=["stove"], meals=["zavtrak", "obed", "uzhin"])
    blocked = [
        recipe_breakfast.model_copy(update={"tool_ids": ["oven"]}),
        recipe_dinner.model_copy(update={"tool_ids": ["oven"]}),
    ]
    candidates = filter_recipes(blocked, request)
    assert _meal_exclusion_counts(candidates, blocked, "zavtrak")["tool_missing"] == 1
    assert _meal_exclusion_counts(candidates, blocked, "uzhin")["tool_missing"] == 1
    assert _meal_exclusion_counts(candidates, blocked, "obed") == {}
