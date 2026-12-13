"""Потребность меню и список продуктов без товаров, магазинов и стоимости."""
from __future__ import annotations

from decimal import Decimal
from typing import Literal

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


class QuantityError(ValueError):
    """Количество нельзя перевести без проверенного коэффициента."""


def convert_quantity(
    qty: Decimal, from_unit: str, to_unit: str, ingredient: Ingredient | None,
) -> Decimal:
    """Перевести количество через коэффициенты справочника, без догадок."""
    if from_unit == to_unit:
        return qty
    if ingredient is None:
        raise QuantityError(f"нет справочника ингредиента для конверсии {from_unit}->{to_unit}")
    if from_unit == "ml" and to_unit == "g":
        if ingredient.density_g_per_ml is None:
            raise QuantityError("нет density_g_per_ml для конверсии ml->g")
        return qty * ingredient.density_g_per_ml
    if from_unit == "g" and to_unit == "ml":
        if ingredient.density_g_per_ml is None:
            raise QuantityError("нет density_g_per_ml для конверсии g->ml")
        return qty / ingredient.density_g_per_ml
    if from_unit == "pcs" and to_unit == "g":
        if ingredient.grams_per_piece is None:
            raise QuantityError("нет grams_per_piece для конверсии pcs->g")
        return qty * ingredient.grams_per_piece
    if from_unit == "g" and to_unit == "pcs":
        if ingredient.grams_per_piece is None:
            raise QuantityError("нет grams_per_piece для конверсии g->pcs")
        return qty / ingredient.grams_per_piece
    if from_unit in ("ml", "pcs") and to_unit in ("ml", "pcs"):
        grams = convert_quantity(qty, from_unit, "g", ingredient)
        return convert_quantity(grams, "g", to_unit, ingredient)
    raise QuantityError(f"неподдерживаемая конверсия {from_unit}->{to_unit}")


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
