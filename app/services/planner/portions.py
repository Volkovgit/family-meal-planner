"""Порции и свежие готовки: чистые функции построения MenuEntry (07 §2).

`choose_portions` подбирает допустимые порции нового блюда при замене:
целевые порции (из формы или исходного слота) притягиваются к сетке
`portion_rules`, а сочетание проверяется по `scale_rules`. Выбор
детерминирован: при одинаковом входе — одинаковый результат.
"""
from __future__ import annotations

import math
from collections.abc import Mapping
from decimal import Decimal
from itertools import product

from app.services.contracts import Meal, MenuEntry, MenuEntryIngredient, Portion, Recipe

_ZERO = Decimal(0)
_MAX_COMBINATIONS = 20_000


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
    recipe: Recipe, day: int, meal: Meal, member_servings: dict[str, Decimal],
    slot_index: int = 0,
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
        slot_index=slot_index,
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


def choose_portions(
    recipe: Recipe, targets: Mapping[str, Decimal], explicit: frozenset[str] = frozenset(),
) -> dict[str, Decimal] | None:
    """Допустимые порции нового рецепта, ближайшие к целевым (07 §2).

    Порции, которые пользователь ввёл явно (`explicit`), обязаны попасть в
    сетку `portion_rules` без изменений: иначе — `None` (значение не годится).
    Унаследованные от исходного блюда порции притягиваются к сетке `portion_rules`;
    если явной сетки нет — к шагу 0.25 в пределах 0.25–3. Значение, уже
    допустимое, сохраняется без изменений. Проверка `scale_rules` — как в
    `build_entry`: сочетание с недопустимым масштабом пропускается.

    Возвращает `None`, если допустимого сочетания нет (нужен ручной выбор).
    Перебор ограничен детерминированно, поэтому результат воспроизводим.
    """
    if not targets:
        return None
    grid = portion_grid(recipe)
    if not grid:
        return None
    candidates: dict[str, list[Decimal]] = {}
    for member_id, target in targets.items():
        if target <= _ZERO:
            return None
        snapped = _nearest(grid, target)
        if member_id in explicit:
            if snapped != target:
                return None
            candidates[member_id] = [target]
        else:
            candidates[member_id] = [snapped] if snapped == target else [snapped, target]
    members = list(candidates)
    best: tuple[Decimal, tuple[Decimal, ...]] | None = None
    combinations = 1
    for member_id in members:
        combinations *= len(candidates[member_id])
    if combinations > _MAX_COMBINATIONS:
        return None
    for combo in product(*(candidates[member_id] for member_id in members)):
        chosen = dict(zip(members, combo, strict=True))
        if not _fits_rules(recipe, chosen):
            continue
        deviation = sum(
            (abs(servings - targets[member_id]) for member_id, servings in chosen.items()), _ZERO
        )
        key = (deviation, combo)
        if best is None or key < best:
            best = key
    if best is None:
        return None
    return dict(zip(members, best[1], strict=True))


def portion_bounds(recipe: Recipe) -> tuple[Decimal, Decimal, Decimal]:
    """Пределы стандартной порции рецепта: (min, max, step) для подсказки."""
    rules = recipe.portion_rules
    if rules is not None:
        return rules.min, rules.max, rules.step
    grid = portion_grid(recipe)
    step = grid[1] - grid[0] if len(grid) > 1 else grid[0]
    return grid[0], grid[-1], step



def _nearest(grid: list[Decimal], target: Decimal) -> Decimal:
    """Ближайший к цели элемент сетки; при равенстве — меньший (детерминизм)."""
    return min(grid, key=lambda value: (abs(value - target), value))


def _fits_rules(recipe: Recipe, member_servings: Mapping[str, Decimal]) -> bool:
    """Сочетание порций допустимо: каждая в сетке, итоговый масштаб — по правилам."""
    try:
        build_entry(recipe, 0, "zavtrak", dict(member_servings))
    except ValueError:
        return False
    return True
