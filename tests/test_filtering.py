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


def test_recipe_metadata_allergen_is_excluded() -> None:
    """Рецепт с metadata.allergens=['milk'] не проходит при allergen_exclusions=['milk']."""
    from app.services.contracts import RecipeMetadata

    recipe = make_recipe(
        id=1,
        metadata=RecipeMetadata(
            primary_meal="zavtrak", meal_types=["zavtrak"], total_min=30, active_min=15,
            allergens=["milk"],
        ),
    )
    checked = make_ingredient(1, composition_reviewed=True)
    result = filter_recipes(
        [recipe], make_request(allergen_exclusions=["milk"]), {1: checked},
    )
    assert result.total() == 0
    assert result.excluded[0].reason == "allergen:milk"

    allowed = filter_recipes(
        [recipe], make_request(allergen_exclusions=["tree_nuts"]), {1: checked},
    )
    assert allowed.total() == 1
    assert allowed.excluded == []


def test_normalized_russian_allergen_matches_english_recipe_code() -> None:
    """«орехи» из настроек семьи после нормализации блокируют рецепт с tree_nuts."""
    from app.services.allergens import normalize_allergens
    from app.services.contracts import RecipeMetadata

    recipe = make_recipe(
        id=1,
        metadata=RecipeMetadata(
            primary_meal="zavtrak", meal_types=["zavtrak"], total_min=30, active_min=15,
            allergens=["tree_nuts"],
        ),
    )
    checked = make_ingredient(1, composition_reviewed=True)
    request = make_request(allergen_exclusions=normalize_allergens(["орехи"]))
    assert request.allergen_exclusions == ["tree_nuts"]
    result = filter_recipes([recipe], request, {1: checked})
    assert result.total() == 0
    assert result.excluded[0].reason == "allergen:tree_nuts"


def _recipe_with_ingredient(
    recipe_id: int, ingredient_id: int, *, expensive: bool, all_meals: bool = False,
) -> Recipe:
    title = "Дорогой суп" if expensive else "Дешёвый суп"
    recipe = make_recipe(
        id=recipe_id,
        title=f"{title} {recipe_id}",
        ingredients=[RecipeIngredient(
            ingredient_id=ingredient_id, quantity=Decimal("200"), unit="g",
        )],
    )
    if all_meals:
        recipe = recipe.model_copy(update={
            "metadata": RecipeMetadata(
                primary_meal="zavtrak", meal_types=list(MEALS), total_min=30, active_min=15,
            ),
        })
    return recipe


def test_economy_mode_excludes_expensive_recipes_when_cheap_pool_is_enough() -> None:
    """P2-01: при достаточном недорогом пуле дорогие рецепты не проходят."""
    expensive_ing = make_ingredient(1, name="Миндаль нарезанный", department="бакалея")
    cheap_ing = make_ingredient(2, name="Картофель", department="овощи-фрукты")
    ingredients = {1: expensive_ing, 2: cheap_ing}
    nuts_recipe = _recipe_with_ingredient(1, 1, expensive=True, all_meals=True)
    cheap_recipes = [
        _recipe_with_ingredient(recipe_id, 2, expensive=False, all_meals=True)
        for recipe_id in range(2, 14)  # 12 разных рецептов на окно повторов 4 дн. × 3 приёма
    ]

    any_mode = filter_recipes([nuts_recipe, *cheap_recipes], make_request(), ingredients)
    assert any_mode.total() == 13 * 3

    economy = filter_recipes(
        [nuts_recipe, *cheap_recipes], make_request(budget_mode="economy"), ingredients,
    )
    assert sorted(recipe.id for recipe in economy.by_meal["zavtrak"]) == list(range(2, 14))
    assert [item.reason for item in economy.excluded] == ["budget_tier"]
    assert economy.excluded[0].recipe_id == 1


def test_economy_mode_is_soft_when_cheap_pool_is_insufficient() -> None:
    """P2-01: если дешёвых не хватает на все слоты, пул ослабляется, а не пустеет."""
    expensive_ing = make_ingredient(1, name="Миндаль нарезанный", department="бакалея")
    cheap_ing = make_ingredient(2, name="Картофель", department="овощи-фрукты")
    ingredients = {1: expensive_ing, 2: cheap_ing}
    nuts_recipe = _recipe_with_ingredient(1, 1, expensive=True)
    potato_recipe = _recipe_with_ingredient(2, 2, expensive=False)

    economy = filter_recipes(
        [nuts_recipe, potato_recipe], make_request(budget_mode="economy"), ingredients,
    )
    assert [recipe.id for recipe in economy.by_meal["zavtrak"]] == [1, 2]
    assert economy.excluded == []


def test_affordability_tiers_and_expensive_names() -> None:
    """Эвристика: крупы/яйца — эконом, орехи/сыр — дорого; специи не путаются с орехами."""
    from app.services.planner.affordability import (
        cost_tier,
        estimate_cost,
        expensive_ingredient_names,
    )

    porridge = make_ingredient(1, name="Хлопья овсяные традиционные", department="бакалея")
    eggs = make_ingredient(2, name="Яйца", department="молочные-яйца")
    almond = make_ingredient(3, name="Миндаль нарезанный лепестками", department="продукты")
    cheese = make_ingredient(4, name="Сыр чеддер тёртый", department="молочные-яйца")
    nutmeg = make_ingredient(5, name="Мускатный орех молотый", department="бакалея")
    ingredients = {item.id: item for item in (porridge, eggs, almond, cheese, nutmeg)}

    cheap = make_recipe(id=1, ingredients=[RecipeIngredient(
        ingredient_id=1, quantity=Decimal("100"), unit="g",
    ), RecipeIngredient(ingredient_id=2, quantity=Decimal("2"), unit="pcs")])
    assert cost_tier(cheap, ingredients) == 0

    expensive = make_recipe(id=2, ingredients=[RecipeIngredient(
        ingredient_id=3, quantity=Decimal("50"), unit="g",
    ), RecipeIngredient(ingredient_id=4, quantity=Decimal("30"), unit="g")])
    estimate = estimate_cost(expensive, ingredients)
    assert estimate.is_expensive
    assert expensive_ingredient_names(expensive, ingredients) == [
        "Миндаль нарезанный лепестками", "Сыр чеддер тёртый",
    ]

    # «Мускатный орех» — специя, а не дорогой орех: один ингредиент даёт средний уровень.
    spice = make_recipe(id=3, ingredients=[RecipeIngredient(
        ingredient_id=5, quantity=Decimal("5"), unit="g",
    )])
    assert cost_tier(spice, ingredients) == 1


def test_economy_mode_keeps_cheap_chicken_and_falls_back_to_beef() -> None:
    chicken = make_ingredient(1, name="Куриное филе", department="мясо-рыба")
    beef = make_ingredient(2, name="Фарш говяжий 15% жира", department="мясо-птица")
    cheese = make_ingredient(3, name="Сыр чеддер тёртый", department="молочные-яйца")
    ingredients = {1: chicken, 2: beef, 3: cheese}
    recipes = [
        _recipe_with_ingredient(1, 1, expensive=False),
        _recipe_with_ingredient(2, 2, expensive=True),
        _recipe_with_ingredient(3, 3, expensive=True),
    ]
    result = filter_recipes(recipes, make_request(budget_mode="economy"), ingredients)
    # Дешёвого пула мало на окно повторов — дорогие остаются как fallback.
    assert [recipe.id for recipe in result.by_meal["zavtrak"]] == [1, 2, 3]
    assert result.excluded == []
    # При принудительном ослаблении (retry поиска) фильтр тоже не режет пул.
    forced = filter_recipes(
        recipes, make_request(budget_mode="economy"), ingredients, relax_economy=True,
    )
    assert [recipe.id for recipe in forced.by_meal["zavtrak"]] == [1, 2, 3]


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


def test_diet_normalizes_russian_string_and_accepts_vegan_for_vegetarian() -> None:
    """P1-05: «вегетарианская» → тег vegetarian; веган подходит вегетарианцу."""
    from app.services.contracts import RecipeMetadata

    vegetarian = make_recipe(
        id=1, title="Овощное рагу",
        metadata=RecipeMetadata(
            primary_meal="zavtrak", meal_types=["zavtrak"], total_min=30, active_min=15,
            diet_tags=["vegetarian"],
        ),
    )
    vegan = make_recipe(
        id=2, title="Овсянка на воде",
        metadata=RecipeMetadata(
            primary_meal="zavtrak", meal_types=["zavtrak"], total_min=30, active_min=15,
            diet_tags=["vegan"],
        ),
    )
    meat = make_recipe(id=3, title="Котлета")
    ingredients = {1: make_ingredient(1, composition_reviewed=True)}

    result = filter_recipes(
        [vegetarian, vegan, meat], make_request(diet="вегетарианская"), ingredients,
    )
    assert sorted(recipe.id for recipe in result.by_meal["zavtrak"]) == [1, 2]
    assert {item.recipe_id: item.reason for item in result.excluded} == {3: "diet:vegetarian"}

    vegan_only = filter_recipes(
        [vegetarian, vegan, meat], make_request(diet="веганская"), ingredients,
    )
    assert [recipe.id for recipe in vegan_only.by_meal["zavtrak"]] == [2]
    assert {item.recipe_id: item.reason for item in vegan_only.excluded} == {
        1: "diet:vegan", 3: "diet:vegan",
    }


def test_diet_by_day_does_not_silently_block_the_catalog() -> None:
    """P1-05: «вегетарианская по пятницам» не блокирует весь каталог молча."""
    from app.services.contracts import RecipeMetadata

    recipe = make_recipe(
        id=1,
        metadata=RecipeMetadata(
            primary_meal="zavtrak", meal_types=["zavtrak"], total_min=30, active_min=15,
            diet_tags=["vegetarian"],
        ),
    )
    ingredients = {1: make_ingredient(1, composition_reviewed=True)}
    result = filter_recipes(
        [recipe], make_request(diet="вегетарианская по пятницам"), ingredients,
    )
    assert result.total() == 1
    assert result.excluded == []


def test_unknown_diet_still_requires_exact_tag() -> None:
    from app.services.contracts import RecipeMetadata

    recipe = make_recipe(
        id=1,
        metadata=RecipeMetadata(
            primary_meal="zavtrak", meal_types=["zavtrak"], total_min=30, active_min=15,
            diet_tags=["vegetarian"],
        ),
    )
    ingredients = {1: make_ingredient(1, composition_reviewed=True)}
    result = filter_recipes([recipe], make_request(diet="кетогенная"), ingredients)
    assert result.total() == 0
    assert result.excluded[0].reason == "diet:кетогенная"


def test_shortage_recommendation_and_meal_shortages() -> None:
    """P1-05: нехватка рецептов — понятная причина и направление действия."""
    from app.services.planner.search import _meal_shortages, _shortage_recommendation

    recipes = [
        make_recipe(id=1, title="Завтрак 1"),
        make_recipe(id=2, title="Завтрак 2"),
        make_recipe(id=3, title="Обед 1", meal="obed"),
        make_recipe(id=4, title="Обед 2", meal="obed"),
        make_recipe(id=5, title="Обед 3", meal="obed"),
        make_recipe(id=6, title="Обед 4", meal="obed"),
        make_recipe(id=7, title="Ужин 1", meal="uzhin"),
        make_recipe(id=8, title="Ужин 2", meal="uzhin"),
        make_recipe(id=9, title="Ужин 3", meal="uzhin"),
        make_recipe(id=10, title="Ужин 4", meal="uzhin"),
    ]
    request = make_request(no_repeat_days=4)
    candidates = filter_recipes(recipes, request)
    shortages = _meal_shortages(request, candidates)
    assert [(item.meal, item.available, item.needed) for item in shortages] == [
        ("zavtrak", 2, 4),
    ]
    text = _shortage_recommendation(request, "zavtrak", 2, 4, 4)
    assert "Не хватает 2 рецепта на завтрак для 4 дн." in text
    assert "уменьшите окно повторов до 2 дн." in text
    assert "Текущего набора хватит не более чем на 2 дн." in text
    assert "отметьте недостающую технику" in text
    assert "снимите отдельные исключения" in text
    # При окне 2 упоминать уменьшение окна не нужно.
    request2 = make_request(no_repeat_days=2)
    candidates2 = filter_recipes(recipes, request2)
    assert _meal_shortages(request2, candidates2) == []
    text2 = _shortage_recommendation(request2, "zavtrak", 1, 2, 2)
    assert "уменьшите окно повторов" not in text2


def test_avoid_oven_excludes_oven_recipes_and_keeps_others() -> None:
    """P2-02: «Без духовки» исключает блюда с инструментом `oven` или тегом «запечённые»."""
    from app.services.contracts import RecipeMetadata

    oven = make_recipe(id=1, title="Запеканка", tool_ids=["oven", "knife"])
    baked_tag = make_recipe(
        id=2, title="Запечённые овощи", tool_ids=["stove"],
        metadata=RecipeMetadata(
            primary_meal="zavtrak", meal_types=["zavtrak"], total_min=30, active_min=15,
            tags=["Завтрак", "запечённые"],
        ),
    )
    stove = make_recipe(id=3, title="Каша", tool_ids=["stove", "pot"])
    ingredients = {1: make_ingredient(1, composition_reviewed=True)}

    result = filter_recipes(
        [oven, baked_tag, stove], make_request(avoid_oven=True), ingredients,
    )

    assert [recipe.id for recipe in result.by_meal["zavtrak"]] == [3]
    assert {item.recipe_id: item.reason for item in result.excluded} == {
        1: "oven_required", 2: "oven_required",
    }


def test_exclude_spicy_excludes_spicy_by_ingredient_and_title() -> None:
    """P2-02: «Без острых блюд» исключает блюдо с чили/кайенским перцем или «острым» в названии."""
    spicy_by_ingredient = make_recipe(
        id=1, title="Буррито",
        ingredients=[RecipeIngredient(
            ingredient_id=10, quantity=Decimal("5"), unit="g",
        )],
    )
    spicy_by_title = make_recipe(id=2, title="Острый суп", tools=["stove", "pot"])
    mild = make_recipe(id=3, title="Каша овсяная", tools=["stove", "pot"])
    ingredients = {
        1: make_ingredient(1, composition_reviewed=True),
        10: make_ingredient(10, name="Приправа чили молотая", composition_reviewed=True),
    }

    result = filter_recipes(
        [spicy_by_ingredient, spicy_by_title, mild],
        make_request(exclude_spicy=True), ingredients,
    )

    assert [recipe.id for recipe in result.by_meal["zavtrak"]] == [3]
    assert {item.recipe_id: item.reason for item in result.excluded} == {
        1: "spicy", 2: "spicy",
    }
    # Без флага ограничение не действует.
    assert filter_recipes(
        [spicy_by_ingredient, spicy_by_title, mild], make_request(), ingredients,
    ).total() == 3


def test_soft_preferences_do_not_exclude_recipes() -> None:
    """P2-02: время/сложность/ПП — мягкие предпочтения, фильтр их не применяет."""
    from app.services.contracts import RecipeMetadata

    slow = make_recipe(
        id=1, title="Пирог",
        metadata=RecipeMetadata(
            primary_meal="zavtrak", meal_types=["zavtrak"], total_min=90, active_min=20,
        ),
        steps=[f"Шаг {index}" for index in range(10)],
    )
    request = make_request(max_total_min=30, difficulty="easy", prefer_light=True)
    result = filter_recipes([slow], request, {1: make_ingredient(1, composition_reviewed=True)})
    assert [recipe.id for recipe in result.by_meal["zavtrak"]] == [1]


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
