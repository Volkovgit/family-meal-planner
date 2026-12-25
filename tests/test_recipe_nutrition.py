"""Тесты калькулятора КБЖУ рецепта по ингредиентам (synthetic фикстуры, офлайн)."""
from __future__ import annotations

from decimal import Decimal

from app.services.contracts import (
    Ingredient,
    Nutrients,
    Recipe,
    RecipeIngredient,
    RecipeNutrition,
    SourceRef,
)
from app.services.recipes.nutrition import calculate_recipe_nutrition


def _ingredient(
    idx: int = 1,
    *,
    name: str = "Ингредиент",
    unit: str = "g",
    kcal: str | None = "100",
    protein: str | None = "10",
    fat: str | None = "5",
    carbs: str | None = "20",
    density: str | None = None,
    grams_per_piece: str | None = None,
) -> Ingredient:
    nutrition = None
    if kcal is not None:
        nutrition = Nutrients(
            kcal=Decimal(kcal),
            protein_g=Decimal(protein) if protein is not None else None,
            fat_g=Decimal(fat) if fat is not None else None,
            carbs_g=Decimal(carbs) if carbs is not None else None,
        )
    return Ingredient(
        id=idx,
        name=name,
        unit=unit,
        department="овощи-фрукты",
        nutrition_per_100g=nutrition,
        density_g_per_ml=Decimal(density) if density is not None else None,
        grams_per_piece=Decimal(grams_per_piece) if grams_per_piece is not None else None,
    )


def _recipe(
    *,
    items: list[RecipeIngredient],
    servings: str | None = "2",
    portion_weight: str | None = None,
) -> Recipe:
    return Recipe(
        id=1,
        revision=1,
        status="needs_review",
        title_ru="Тестовое блюдо",
        source=SourceRef(name="manual", source_id="calc-1"),
        ingredients=items,
        base_servings=Decimal(servings) if servings is not None else None,
        portion_weight_g=Decimal(portion_weight) if portion_weight is not None else None,
        nutrition=RecipeNutrition(),
    )


def test_calculates_per_portion_from_gram_ingredients() -> None:
    ingredients = {
        1: _ingredient(1, name="Крупа", kcal="100", protein="10", fat="5", carbs="20"),
        2: _ingredient(2, name="Масло", kcal="900", protein="0", fat="100", carbs="0"),
    }
    recipe = _recipe(
        items=[
            RecipeIngredient(ingredient_id=1, quantity=Decimal("200"), unit="g"),
            RecipeIngredient(ingredient_id=2, quantity=Decimal("10"), unit="g"),
        ],
        servings="2",
    )

    result = calculate_recipe_nutrition(recipe, ingredients)

    assert result.complete
    assert result.problems == ()
    assert result.total_grams == Decimal("210")
    assert result.nutrition.precision == "estimated"
    assert result.nutrition.per_100g is None
    portion = result.nutrition.per_portion
    assert portion is not None
    # 200 г крупы = 200 ккал, 10 г масла = 90 ккал; итого 290 / 2 = 145 ккал.
    assert portion.kcal == Decimal("145")
    assert portion.protein_g == Decimal("10.0")
    assert portion.fat_g == Decimal("10.0")
    assert portion.carbs_g == Decimal("20.0")


def test_converts_ml_and_pieces_to_grams() -> None:
    ingredients = {
        1: _ingredient(
            1, name="Молоко", unit="ml", kcal="50", protein="3", fat="2", carbs="5",
            density="1.2",
        ),
        2: _ingredient(
            2, name="Яйцо", unit="pcs", kcal="150", protein="12", fat="10", carbs="1",
            grams_per_piece="50",
        ),
    }
    recipe = _recipe(
        items=[
            RecipeIngredient(ingredient_id=1, quantity=Decimal("100"), unit="ml"),
            RecipeIngredient(ingredient_id=2, quantity=Decimal("2"), unit="pcs"),
        ],
        servings="2",
    )

    result = calculate_recipe_nutrition(recipe, ingredients)

    assert result.complete
    # 120 г молока = 60 ккал; 100 г яйца = 150 ккал; итого 210 / 2 = 105.
    assert result.total_grams == Decimal("220")
    assert result.nutrition.per_portion is not None
    assert result.nutrition.per_portion.kcal == Decimal("105")


def test_grams_for_nutrition_overrides_unit_conversion() -> None:
    ingredients = {1: _ingredient(1, name="Сметана", unit="pcs", kcal="200")}
    recipe = _recipe(
        items=[
            RecipeIngredient(
                ingredient_id=1,
                quantity=Decimal("1"),
                unit="pcs",
                grams_for_nutrition=Decimal("50"),
            ),
        ],
        servings="1",
    )

    result = calculate_recipe_nutrition(recipe, ingredients)

    assert result.complete
    assert result.total_grams == Decimal("50")
    assert result.nutrition.per_portion is not None
    assert result.nutrition.per_portion.kcal == Decimal("100")


def test_missing_ingredient_nutrition_blocks_calculation() -> None:
    ingredients = {1: _ingredient(1, name="Творог", kcal=None)}
    recipe = _recipe(
        items=[RecipeIngredient(ingredient_id=1, quantity=Decimal("100"), unit="g")],
        servings="2",
    )

    result = calculate_recipe_nutrition(recipe, ingredients)

    assert not result.complete
    assert result.nutrition.per_portion is None
    assert result.nutrition.precision == "unknown"
    assert any("Творог" in problem and "нет КБЖУ" in problem for problem in result.problems)


def test_unconvertible_unit_blocks_calculation() -> None:
    ingredients = {1: _ingredient(1, name="Молоко", unit="ml", kcal="50", density=None)}
    recipe = _recipe(
        items=[RecipeIngredient(ingredient_id=1, quantity=Decimal("100"), unit="ml")],
        servings="2",
    )

    result = calculate_recipe_nutrition(recipe, ingredients)

    assert not result.complete
    assert result.nutrition.per_portion is None
    assert result.problems == ("«Молоко»: перевод мл → г: не указана плотность продукта (г/мл)",)


def test_missing_servings_blocks_calculation() -> None:
    ingredients = {1: _ingredient(1, name="Овощ", kcal="40")}
    recipe = _recipe(
        items=[RecipeIngredient(ingredient_id=1, quantity=Decimal("100"), unit="g")],
        servings=None,
    )

    result = calculate_recipe_nutrition(recipe, ingredients)

    assert not result.complete
    assert result.nutrition.per_portion is None
    assert "неизвестно число базовых порций" in result.problems


def test_per_100g_uses_confirmed_portion_weight() -> None:
    ingredients = {1: _ingredient(1, name="Рагу", kcal="100", protein="4", fat="4", carbs="8")}
    recipe = _recipe(
        items=[RecipeIngredient(ingredient_id=1, quantity=Decimal("500"), unit="g")],
        servings="2",
        portion_weight="250",
    )

    result = calculate_recipe_nutrition(recipe, ingredients)

    assert result.complete
    portion = result.nutrition.per_portion
    per_100g = result.nutrition.per_100g
    assert portion is not None
    assert per_100g is not None
    assert portion.kcal == Decimal("250")
    assert per_100g.kcal == Decimal("100")
    assert result.nutrition.precision == "estimated"
    assert result.nutrition.source_notes is not None
