"""Расчёт КБЖУ рецепта по ингредиентам справочника.

Калькулятор суммирует вклады ингредиентов (КБЖУ на 100 г из справочника ×
масса ингредиента в граммах), делит итог на число базовых порций и возвращает
оценку `precision="estimated"`. Масса готового выхода не выводится из суммы
сырых масс: КБЖУ готового блюда на 100 г считается только при явно заданной
`portion_weight_g` (подтверждённой массе порции).
"""
from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass
from decimal import ROUND_HALF_UP, Decimal

from app.services.contracts import Ingredient, Nutrients, Recipe, RecipeNutrition
from app.services.shopping.requirements import QuantityError, convert_quantity

_KCAL_QUANTUM = Decimal("1")
_MACRO_QUANTUM = Decimal("0.1")


@dataclass(frozen=True)
class RecipeNutritionCalculation:
    """Результат расчёта КБЖУ рецепта и причины, если расчёт неполный."""

    nutrition: RecipeNutrition
    problems: tuple[str, ...]
    total_grams: Decimal | None = None

    @property
    def complete(self) -> bool:
        return not self.problems and self.nutrition.per_portion is not None


def _round_nutrients(value: Nutrients) -> Nutrients:
    return Nutrients(
        kcal=value.kcal.quantize(_KCAL_QUANTUM, rounding=ROUND_HALF_UP),
        protein_g=(
            value.protein_g.quantize(_MACRO_QUANTUM, rounding=ROUND_HALF_UP)
            if value.protein_g is not None
            else None
        ),
        fat_g=(
            value.fat_g.quantize(_MACRO_QUANTUM, rounding=ROUND_HALF_UP)
            if value.fat_g is not None
            else None
        ),
        carbs_g=(
            value.carbs_g.quantize(_MACRO_QUANTUM, rounding=ROUND_HALF_UP)
            if value.carbs_g is not None
            else None
        ),
    )


def calculate_recipe_nutrition(
    recipe: Recipe,
    ingredients: Mapping[int, Ingredient],
) -> RecipeNutritionCalculation:
    """Посчитать КБЖУ рецепта по ингредиентам справочника.

    Возвращает неполный результат (precision="unknown", per_portion=None), если
    у какого-то ингредиента нет КБЖУ на 100 г, не удалось перевести единицы в
    граммы или не указано число порций. Неизвестный вклад не считается нулём.
    """
    problems: list[str] = []
    total: Nutrients | None = None
    total_grams = Decimal(0)

    if recipe.base_servings is None or recipe.base_servings <= 0:
        problems.append("неизвестно число базовых порций")
    if not recipe.ingredients:
        problems.append("нет ингредиентов")

    for item in recipe.ingredients:
        ingredient = ingredients.get(item.ingredient_id)
        if ingredient is None:
            problems.append(f"неизвестный ингредиент id={item.ingredient_id}")
            continue
        if item.grams_for_nutrition is not None:
            grams = item.grams_for_nutrition
        else:
            try:
                grams = convert_quantity(item.quantity, item.unit, "g", ingredient)
            except QuantityError as exc:
                problems.append(str(exc))
                continue
        if ingredient.nutrition_per_100g is None:
            problems.append(f"«{ingredient.name}» (id={ingredient.id}): нет КБЖУ на 100 г")
            continue
        contribution = ingredient.nutrition_per_100g.scaled(grams / Decimal(100))
        total = contribution if total is None else total.plus(contribution)
        total_grams += grams

    if problems or total is None or recipe.base_servings is None:
        return RecipeNutritionCalculation(
            nutrition=RecipeNutrition(precision="unknown"),
            problems=tuple(problems) if problems else ("нет данных для расчёта",),
        )

    per_portion = _round_nutrients(total.scaled(Decimal(1) / recipe.base_servings))
    per_100g = None
    notes = (
        "Оценка по ингредиентам: сумма КБЖУ ингредиентов из справочника (на 100 г) "
        "с пересчётом масс; итог на базовый рецепт разделён на base_servings. "
        "Масса готового выхода не выводится из суммы сырых масс."
    )
    if recipe.portion_weight_g is not None:
        per_100g = per_portion.scaled(Decimal(100) / recipe.portion_weight_g)
        notes += " КБЖУ на 100 г готового блюда пересчитано из заданной массы порции."
    else:
        notes += " КБЖУ на 100 г готового блюда не рассчитывается без подтверждённой массы порции."

    return RecipeNutritionCalculation(
        nutrition=RecipeNutrition(
            per_100g=per_100g,
            per_portion=per_portion,
            precision="estimated",
            source_notes=notes,
        ),
        problems=(),
        total_grams=total_grams,
    )
