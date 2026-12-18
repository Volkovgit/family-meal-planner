"""Потребность меню и список продуктов без товаров, магазинов и стоимости."""
from __future__ import annotations

from decimal import Decimal
from typing import Literal

from app.log import get_logger
from app.services.contracts import (
    HomeItem,
    Ingredient,
    IngredientNeed,
    MenuDraft,
    MenuEntry,
    MenuPlan,
    NotPurchasedItem,
    OnHandItem,
    ShoppingItem,
    ShoppingList,
    Unit,
)

log = get_logger(__name__)

_UNIT_LABELS: dict[str, str] = {"g": "г", "ml": "мл", "pcs": "шт."}


def unit_label(unit: str) -> str:
    """Русская подпись единицы измерения (г/мл/шт.)."""
    return _UNIT_LABELS.get(unit, unit)


class QuantityError(ValueError):
    """Количество нельзя перевести без проверенного коэффициента."""


def describe_quantity_problem(
    ingredient: Ingredient | None, from_unit: str, to_unit: str,
) -> str:
    """Понятная причина, почему количество нельзя перевести (08 §2).

    Без технических имён полей: сообщает пару единиц и какого коэффициента не хватает.
    """
    if from_unit == to_unit:
        return "единицы совпадают"
    pair = f"{unit_label(from_unit)} → {unit_label(to_unit)}"
    if ingredient is None:
        return f"продукт отсутствует в справочнике для перевода {pair}"
    if {from_unit, to_unit} == {"ml", "g"}:
        if ingredient.density_g_per_ml is None:
            return f"перевод {pair}: не указана плотность продукта (г/мл)"
        return f"перевод {pair} невозможен"
    if {from_unit, to_unit} == {"pcs", "g"}:
        if ingredient.grams_per_piece is None:
            return f"перевод {pair}: не указана масса одной штуки (г)"
        return f"перевод {pair} невозможен"
    if {from_unit, to_unit} == {"ml", "pcs"}:
        missing: list[str] = []
        if ingredient.density_g_per_ml is None:
            missing.append("плотность продукта (г/мл)")
        if ingredient.grams_per_piece is None:
            missing.append("масса одной штуки (г)")
        if missing:
            return f"перевод {pair}: не указаны " + " и ".join(missing)
        return f"перевод {pair} невозможен"
    return f"неподдерживаемый перевод {pair}"


def _conversion_error(
    ingredient: Ingredient, from_unit: str, to_unit: str,
) -> QuantityError:
    problem = describe_quantity_problem(ingredient, from_unit, to_unit)
    return QuantityError(f"«{ingredient.name}»: {problem}")


def convert_quantity(
    qty: Decimal, from_unit: str, to_unit: str, ingredient: Ingredient | None,
) -> Decimal:
    """Перевести количество через коэффициенты справочника, без догадок."""
    if from_unit == to_unit:
        return qty
    if ingredient is None:
        raise QuantityError(
            f"не удалось перевести количество {unit_label(from_unit)} → "
            f"{unit_label(to_unit)}: продукт отсутствует в справочнике"
        )
    if from_unit == "ml" and to_unit == "g":
        if ingredient.density_g_per_ml is None:
            raise _conversion_error(ingredient, from_unit, to_unit)
        return qty * ingredient.density_g_per_ml
    if from_unit == "g" and to_unit == "ml":
        if ingredient.density_g_per_ml is None:
            raise _conversion_error(ingredient, from_unit, to_unit)
        return qty / ingredient.density_g_per_ml
    if from_unit == "pcs" and to_unit == "g":
        if ingredient.grams_per_piece is None:
            raise _conversion_error(ingredient, from_unit, to_unit)
        return qty * ingredient.grams_per_piece
    if from_unit == "g" and to_unit == "pcs":
        if ingredient.grams_per_piece is None:
            raise _conversion_error(ingredient, from_unit, to_unit)
        return qty / ingredient.grams_per_piece
    if from_unit in ("ml", "pcs") and to_unit in ("ml", "pcs"):
        grams = convert_quantity(qty, from_unit, "g", ingredient)
        return convert_quantity(grams, "g", to_unit, ingredient)
    raise _conversion_error(ingredient, from_unit, to_unit)


def unresolved_reasons(
    needs: list[IngredientNeed],
    ingredients: dict[int, Ingredient],
    unresolved: list[int],
) -> dict[int, str]:
    """Причины по каждому unresolved-ингредиенту: какие единицы не переводятся и почему."""
    units_by_id: dict[int, list[str]] = {}
    for need in needs:
        if need.ingredient_id in unresolved:
            units = units_by_id.setdefault(need.ingredient_id, [])
            if need.unit not in units:
                units.append(need.unit)
    reasons: dict[int, str] = {}
    for ingredient_id in unresolved:
        ingredient = ingredients.get(ingredient_id)
        if ingredient is None:
            reasons[ingredient_id] = "продукт отсутствует в справочнике"
            continue
        problems: list[str] = []
        for unit in units_by_id.get(ingredient_id, []):
            if unit == ingredient.unit:
                continue
            problem = describe_quantity_problem(ingredient, unit, ingredient.unit)
            if problem not in problems:
                problems.append(problem)
        if not problems:
            problems.append(
                f"не удалось перевести количество в единицы продукта "
                f"({unit_label(ingredient.unit)})"
            )
        reasons[ingredient_id] = "; ".join(problems)
    return reasons


def units_convertible(ingredient: Ingredient, unit: str) -> bool:
    """Можно ли перевести единицу рецепта в единицу справочника без догадок."""
    try:
        convert_quantity(Decimal(1), unit, ingredient.unit, ingredient)
    except QuantityError:
        return False
    return True


def ingredient_needs(entries: list[MenuEntry]) -> list[IngredientNeed]:
    """Сложить фактические количества всех приготовлений, сохраняя единицы."""
    totals: dict[tuple[int, Unit], Decimal] = {}
    for entry in entries:
        for item in entry.ingredients:
            key = item.ingredient_id, item.unit
            totals[key] = totals.get(key, Decimal(0)) + item.quantity
    return [
        IngredientNeed(ingredient_id=ingredient_id, quantity=quantity, unit=unit)
        for (ingredient_id, unit), quantity in sorted(totals.items())
    ]


def build_shopping_list(
    needs: list[IngredientNeed], ingredients: dict[int, Ingredient], on_hand: list[OnHandItem],
) -> ShoppingList:
    """Разделить потребность на покупку, домашние и непокупные ресурсы."""
    totals: dict[int, Decimal] = {}
    unresolved: set[int] = set()
    for need in needs:
        ingredient = ingredients.get(need.ingredient_id)
        if ingredient is None:
            unresolved.add(need.ingredient_id)
            continue
        try:
            quantity = convert_quantity(need.quantity, need.unit, ingredient.unit, ingredient)
        except QuantityError:
            unresolved.add(need.ingredient_id)
            continue
        totals[need.ingredient_id] = totals.get(need.ingredient_id, Decimal(0)) + quantity

    home_by_id = {item.ingredient_id: item for item in on_hand if item.enough}
    result = ShoppingList(needs=needs, unresolved=sorted(unresolved))
    for ingredient_id, needed in sorted(totals.items()):
        if ingredient_id in unresolved:
            continue
        ingredient = ingredients[ingredient_id]
        if ingredient.purchase_policy.kind == "not_purchased":
            result.not_purchased.append(NotPurchasedItem(
                ingredient_id=ingredient_id, needed_qty=needed, unit=ingredient.unit,
                reason=ingredient.purchase_policy.reason or "",
            ))
            continue
        home = home_by_id.get(ingredient_id)
        if home is not None:
            try:
                confirmed = convert_quantity(
                    home.confirmed_for_qty, home.unit, ingredient.unit, ingredient,
                ) if home.confirmed_for_qty is not None else None
            except QuantityError:
                confirmed = None
            status: Literal["pending", "confirmed", "outdated"] = (
                "pending" if confirmed is None else "confirmed" if confirmed >= needed else "outdated"
            )
            result.home_items.append(HomeItem(
                ingredient_id=ingredient_id, needed_qty=needed, unit=ingredient.unit,
                confirmed_for_qty=confirmed, confirmation_status=status,
            ))
            continue
        result.items.append(ShoppingItem(
            ingredient_id=ingredient_id, name=ingredient.name, department=ingredient.department,
            quantity=needed, unit=ingredient.unit,
        ))
    result.items.sort(key=lambda item: (item.department, item.name, item.ingredient_id))
    return result


def shopping_list_for(menu: MenuDraft | MenuPlan) -> ShoppingList:
    """Читать сохранённый список; старые документы восстанавливать из снимков."""
    if menu.shopping_list is not None:
        return menu.shopping_list
    ingredients = {
        ingredient_id: ingredient
        for snapshot in menu.recipe_snapshots for ingredient_id, ingredient in snapshot.ingredients.items()
    }
    return build_shopping_list(ingredient_needs(menu.entries), ingredients, menu.request_snapshot.on_hand)


def menu_unresolved_reasons(menu: MenuDraft | MenuPlan) -> dict[int, str]:
    """Понятные причины unresolved для снимка меню (без изменения контракта ShoppingList)."""
    shopping = shopping_list_for(menu)
    if not shopping.unresolved:
        return {}
    ingredients = {
        ingredient_id: ingredient
        for snapshot in menu.recipe_snapshots
        for ingredient_id, ingredient in snapshot.ingredients.items()
    }
    return unresolved_reasons(shopping.needs, ingredients, shopping.unresolved)
