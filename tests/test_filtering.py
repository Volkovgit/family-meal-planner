"""Инвентарь доступен всегда: пресеты кухни дают выполнимые рецепты (E2E-01)."""
from __future__ import annotations

import json
from decimal import Decimal
from pathlib import Path

import pytest
from sqlalchemy.orm import Session

from app.services.contracts import (
    MEALS,
    FamilyProfile,
    Ingredient,
    MenuRequest,
    Recipe,
    RecipeIngredient,
    RecipeMetadata,
)
from app.services.planner.filtering import filter_recipes
from app.services.planner.search import generate
from app.services.recipes.seed_tools import SEED_TOOL_PRESETS, seed
from app.services.recipes.service import CatalogService
from app.services.recipes.tool_kinds import INVENTORY_TOOL_IDS
from tests.factories import make_ingredient, make_recipe, make_request

SEED_DIR = Path(__file__).resolve().parents[1] / "data" / "seed"
BUNDLES = ("initial_breakfast.json", "initial_breakfast_extra.json", "initial_mains.json")
_TOOL_NAMES = {
    "stove": "Плита", "pot": "Кастрюля", "pan": "Сковорода", "oven": "Духовка",
    "multicooker": "Мультиварка", "broiler": "Гриль", "microwave": "Микроволновка",
    "blender": "Блендер", "two_frying_pans": "Две сковороды", "knife": "Нож",
    "board": "Доска", "baking_dish": "Форма", "whisk": "Венчик",
}


def _load_bundle(name: str) -> tuple[list[Ingredient], list[Recipe]]:
    payload = json.loads((SEED_DIR / name).read_text(encoding="utf-8"))
    ingredients = [Ingredient.model_validate(item) for item in payload["ingredients"]]
    recipes = [Recipe.model_validate({**item, "status": "approved"}) for item in payload["recipes"]]
    return ingredients, recipes


def _preset_request(tool_ids: list[str]) -> MenuRequest:
    return make_request(available_tool_ids=tool_ids, meals=list(MEALS))


def _all_bundle_recipes() -> tuple[dict[int, Ingredient], list[Recipe]]:
    ingredients: dict[int, Ingredient] = {}
    recipes: list[Recipe] = []
    for name in BUNDLES:
        bundle_ingredients, bundle_recipes = _load_bundle(name)
        ingredients.update({item.id: item for item in bundle_ingredients})
        recipes.extend(bundle_recipes)
    return ingredients, recipes


@pytest.mark.parametrize("preset_name", list(SEED_TOOL_PRESETS))
def test_every_preset_keeps_at_least_one_recipe_per_meal(
    session: Session, preset_name: str,
) -> None:
    """Каждый пресет обязан позволять собрать меню по всем трём приёмам (E2E-01)."""
    seed(session)
    ingredients, recipes = _all_bundle_recipes()
    result = filter_recipes(recipes, _preset_request(SEED_TOOL_PRESETS[preset_name]), ingredients)
    counts = {meal: len(result.by_meal.get(meal, [])) for meal in MEALS}
    assert all(count >= 1 for count in counts.values()), {preset_name: counts}


def test_recipe_needing_inventory_tools_is_not_blocked() -> None:
    recipe = make_recipe(tool_ids=["stove", "knife", "board", "measuring_cup", "colander"])
    result = filter_recipes([recipe], make_request(available_tool_ids=["stove"]))
    assert result.total() > 0
    assert recipe_uses_inventory(recipe)


def recipe_uses_inventory(recipe: Recipe) -> bool:
    return bool(set(recipe.tool_ids or []) & INVENTORY_TOOL_IDS)


def test_preset_missing_equipment_still_excludes_recipe() -> None:
    recipe = make_recipe(tool_ids=["oven", "knife"])
    result = filter_recipes([recipe], make_request(available_tool_ids=["stove"]))
    assert result.total() == 0
    assert result.excluded[0].reason == "tool_missing:oven"


def test_baseline_preset_persists_only_equipment() -> None:
    assert set(SEED_TOOL_PRESETS["Базовая кухня"]) == {"stove", "pot", "pan"}
    assert set(SEED_TOOL_PRESETS["Минимум"]) == {"stove", "pan"}
    assert set(SEED_TOOL_PRESETS["С духовкой"]) == {"oven", "stove", "pot", "pan", "multicooker"}
    for tool_ids in SEED_TOOL_PRESETS.values():
        assert not set(tool_ids) & INVENTORY_TOOL_IDS


def test_family_profile_keeps_equipment_ids_only() -> None:
    profile = FamilyProfile(
        members=[{"id": "m1", "label": "Аня", "kcal_target": Decimal(1800)}],
        available_tool_ids=SEED_TOOL_PRESETS["Базовая кухня"],
        restrictions_answered=True, tools_answered=True,
    )
    assert all(tool_id in set(SEED_TOOL_PRESETS["Базовая кухня"]) for tool_id in profile.available_tool_ids)


def test_inventory_not_required_in_catalog_service(session: Session) -> None:
    """Классификация не мешает CatalogService заливать полный справочник."""
    seed(session)
    catalog = CatalogService(session)
    tools = catalog.list_tools()
    assert len(tools) == 39
    assert all(tool.usage in {"equipment", "inventory"} for tool in tools)
    assert {tool.id for tool in tools if tool.usage == "inventory"} <= INVENTORY_TOOL_IDS
    assert not {tool.id for tool in tools if tool.usage == "inventory"} & {
        "oven", "stove", "pot", "pan", "multicooker",
    }


def test_recipe_with_unconvertible_unit_is_excluded() -> None:
    """ml рецепта при справочнике g без плотности — не выбирается. (synthetic)"""
    recipe = make_recipe(ingredients=[
        RecipeIngredient(ingredient_id=1, quantity=Decimal("100"), unit="ml"),
    ])
    result = filter_recipes([recipe], make_request(), {1: make_ingredient(1, unit="g")})
    assert result.total() == 0
    assert result.excluded[0].reason == "unit_missing:1"


def test_filter_without_catalog_skips_unit_guard() -> None:
    """Без справочника фильтр не падает и не выдумывает причину. (synthetic)"""
    recipe = make_recipe(ingredients=[
        RecipeIngredient(ingredient_id=1, quantity=Decimal("100"), unit="ml"),
    ])
    result = filter_recipes([recipe], make_request())
    assert result.total() > 0
    assert result.excluded == []


def _two_meal_recipe(recipe_id: int = 1) -> Recipe:
    return make_recipe(
        id=recipe_id,
        meal="zavtrak",
        metadata=RecipeMetadata(
            primary_meal="zavtrak", meal_types=["zavtrak", "obed"],
            total_min=30, active_min=15,
        ),
    )


def test_scoped_dislike_excludes_recipe_only_from_its_meal() -> None:
    recipe = _two_meal_recipe()
    request = make_request(disliked_recipe_ids_by_slot={"zavtrak": [recipe.id]})

    result = filter_recipes([recipe], request, {1: make_ingredient()})

    assert "zavtrak" not in result.by_meal
    assert [item.id for item in result.by_meal["obed"]] == [recipe.id]
    assert result.excluded == []


def test_scoped_dislike_in_every_own_meal_excludes_recipe() -> None:
    recipe = _two_meal_recipe()
    request = make_request(
        disliked_recipe_ids_by_slot={"zavtrak": [recipe.id], "obed": [recipe.id]},
    )

    result = filter_recipes([recipe], request, {1: make_ingredient()})

    assert result.total() == 0
    assert [reason.reason for reason in result.excluded] == ["disliked"]


def test_scoped_dislike_for_snacks_does_not_block_main_meals() -> None:
    recipe = make_recipe(id=1, tools=None)
    request = make_request(disliked_recipe_ids_by_slot={"perekus": [recipe.id]})

    result = filter_recipes([recipe], request, {1: make_ingredient()})

    assert [item.id for item in result.by_meal["zavtrak"]] == [recipe.id]
    assert result.excluded == []


def test_legacy_dislike_still_excludes_globally_without_scopes() -> None:
    recipe = make_recipe(id=1, tools=None)
    request = make_request(disliked_recipe_ids=[recipe.id])

    result = filter_recipes([recipe], request, {1: make_ingredient()})

    assert result.total() == 0
    assert [reason.reason for reason in result.excluded] == ["disliked"]


def test_unconvertible_unit_recipe_never_reaches_generation() -> None:
    """Регресс: ml против g без плотности отсекается до поиска меню. (synthetic)"""
    recipe = make_recipe(ingredients=[
        RecipeIngredient(ingredient_id=1, quantity=Decimal("100"), unit="ml"),
    ])
    result = generate(
        request=make_request(), recipes=[recipe],
        ingredients={1: make_ingredient(1, unit="g")}, deadline_s=5,
    )
    assert result.status == "no_solution_found"
    assert result.draft is None
    assert result.diagnostics["excluded_unit_missing"] == "1"
