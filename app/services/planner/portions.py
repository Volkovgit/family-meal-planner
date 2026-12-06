"""Порции и свежие готовки: чистые функции построения MenuEntry (07 §2)."""
from __future__ import annotations

import math
from decimal import Decimal

from app.services.contracts import Meal, MenuEntry, MenuEntryIngredient, Portion, Recipe

_ZERO = Decimal(0)


def portion_grid(recipe: Recipe) -> list[Decimal]:
    """Порции по явным правилам; без них — политика подбора 0.25–3 с шагом 0.25."""
    rules = recipe.portion_rules
    if rules is None:
        return [Decimal(n) / 4 for n in range(1, 13)]
    if rules.step <= _ZERO:
        raise ValueError(f"recipe id={recipe.id}: portion_rules.step должен быть > 0")
    grid: list[Decimal] = []
    k = 0
    while True:
        s = rules.min + rules.step * k
        if s > rules.max:
            break
        grid.append(s)
        k += 1
    return grid


def scale_allowed(recipe: Recipe, scale: Decimal) -> bool:
    """Явные scale_rules ограничивают масштаб; без них — пропорциональная готовка."""
    rules = recipe.scale_rules
    if rules is None:
        return scale > _ZERO
    if scale < rules.min or scale > rules.max:
        return False
    if rules.scalable:
        return True
    return scale == scale.to_integral_value()


def build_entry(
    recipe: Recipe, day: int, meal: Meal, member_servings: dict[str, Decimal]
) -> MenuEntry:
    """Полный MenuEntry приёма по 07 §2.

    S = sum(s) по участникам. Scalable: scale = S / base_servings (в
    scale_rules, иначе ValueError), cooked = S, unused = 0. Не scalable:
    scale = ceil(S / base_servings) — целый, cooked = scale * base,
    unused = cooked - S. Ингредиенты = базовое количество * scale.
    Остаток оплачивается, но не идёт в калории.
    """
    if recipe.base_servings is None or recipe.base_servings <= _ZERO:
        raise ValueError(f"recipe id={recipe.id}: неизвестны base_servings")
    per_portion = recipe.nutrition.per_portion
    if per_portion is None:
        raise ValueError(f"recipe id={recipe.id}: нет nutrition.per_portion")
    if not member_servings:
        raise ValueError(f"recipe id={recipe.id}: нет порций участников")
    portion_rules = recipe.portion_rules
    for member_id, servings in member_servings.items():
        if servings <= _ZERO or (portion_rules is not None and (
            not portion_rules.min <= servings <= portion_rules.max
            or (servings - portion_rules.min) % portion_rules.step != 0
        )):
            raise ValueError(f"recipe id={recipe.id}: порция {member_id}={servings} вне portion_rules")

    total = sum(member_servings.values(), _ZERO)
    if total <= _ZERO:
        raise ValueError(f"recipe id={recipe.id}: сумма порций S должна быть > 0")
    base = recipe.base_servings
    rules = recipe.scale_rules
    if rules is None or rules.scalable:
        scale = total / base
        cooked = total
        unused = _ZERO
    else:
        scale = Decimal(math.ceil(total / base))
        cooked = scale * base
        unused = cooked - total
    if not scale_allowed(recipe, scale):
        raise ValueError(f"recipe id={recipe.id}: масштаб {scale} вне scale_rules {rules}")

    portions = [
        Portion(
            member_id=member_id,
            servings=s,
            weight_g=s * recipe.portion_weight_g if recipe.portion_weight_g is not None else None,
            nutrients=per_portion.scaled(s),
        )
        for member_id, s in member_servings.items()
    ]
    ingredients = [
        MenuEntryIngredient(
            ingredient_id=ri.ingredient_id,
            quantity=ri.quantity * scale,
            unit=ri.unit,
        )
        for ri in recipe.ingredients
    ]
    return MenuEntry(
        day=day,
        meal=meal,
        recipe_id=recipe.id,
        recipe_revision=recipe.revision,
        recipe_scale=scale,
        cooked_servings=cooked,
        unused_servings=unused,
        portions=portions,
        ingredients=ingredients,
        total_min=recipe.metadata.total_min,
        active_min=recipe.metadata.active_min,
    )
