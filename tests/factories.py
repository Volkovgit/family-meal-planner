"""Синтетические строители документов для тестов.

Все данные синтетические (synthetic), реальную квоту каталога не закрывают.
"""
from __future__ import annotations

from datetime import date, datetime
from decimal import Decimal
from zoneinfo import ZoneInfo

from app.services.contracts import (
    BasketQuote,
    Ingredient,
    MenuEntry,
    MenuEntryIngredient,
    MenuPlan,
    MenuRequest,
    Nutrients,
    Portion,
    PortionRules,
    PriceObservation,
    PriceSnapshot,
    Provenance,
    QuoteItem,
    Recipe,
    RecipeIngredient,
    RecipeMetadata,
    RecipeNutrition,
    RecipeSnapshot,
    ScaleRules,
    SourceRef,
    StoreContext,
    StoreProduct,
    ValidationResult,
)

TZ = ZoneInfo("Europe/Moscow")
NOW = datetime(2026, 12, 2, 12, 0, tzinfo=TZ)


def nutrients(kcal: str, p: str = "5", f: str = "5", c: str = "20") -> Nutrients:
    return Nutrients(kcal=Decimal(kcal), protein_g=Decimal(p), fat_g=Decimal(f),
                     carbs_g=Decimal(c))


def make_ingredient(id: int = 1, name: str = "Овсянка", unit: str = "g",
                    department: str = "бакалея", **kw) -> Ingredient:
    return Ingredient(id=id, name=name, unit=unit, department=department, **kw)


def make_recipe(id: int = 1, title: str = "Каша овсяная", meal: str = "zavtrak",
                kcal_per_portion: str = "400",
                tools: list[str] | tuple[str, ...] | None = ("stove", "pot"),
                **kw) -> Recipe:
    per_portion = nutrients(kcal_per_portion)
    defaults = dict(
        id=id, revision=1, status="approved", title_ru=title,
        source=SourceRef(name="manual", source_id=f"m{id}"),
        ingredients=[RecipeIngredient(ingredient_id=1, quantity=Decimal("200"), unit="g")],
        tool_ids=list(tools) if tools is not None else None,
        steps=["Смешайте ингредиенты из таблицы", "Готовьте 15 минут"],
        base_servings=Decimal("4"),
        portion_weight_g=Decimal("300"),
        nutrition=RecipeNutrition(
            per_100g=per_portion.scaled(Decimal(100) / Decimal(str(kw.get("portion_weight_g", 300)))),
            per_portion=per_portion, precision="manual"),
        metadata=RecipeMetadata(primary_meal=meal, meal_types=[meal],
                                total_min=30, active_min=15),
        portion_rules=PortionRules(min=Decimal("0.5"), max=Decimal("2"),
                                   step=Decimal("0.25")),
        scale_rules=ScaleRules(scalable=True, min=Decimal("0.5"), max=Decimal("3")),
    )
    defaults.update(kw)
    return Recipe(**defaults)


def make_request(snacks_per_day: int = 0, **kw) -> MenuRequest:
    defaults = dict(
        snacks_per_day=snacks_per_day,
        week_key="2026-W50",
        shopping_date=date(2026, 12, 6),
        members=[
            {"id": "m1", "label": "Аня", "kcal_target": 1800},
            {"id": "m2", "label": "Борис", "kcal_target": 2400},
        ],
        budget_kopecks=700000,
        restrictions_answered=True,
        tools_answered=True,
        available_tool_ids=["stove", "pot", "pan", "knife", "board", "oven"],
        store_id=1,
    )
    defaults.update(kw)
    return MenuRequest(**defaults)


def make_store(id: int = 1) -> StoreContext:
    return StoreContext(
        id=id, chain="lenta", external_store_id="1453", address="Москва, тестовая, 1",
        channel="lo", resolution_source="mcp", resolved_at=NOW,
    )


def make_product(sku: str = "100", name: str = "Овсянка 900г", pack_qty: str = "900",
                 **kw) -> StoreProduct:
    return StoreProduct(sku=sku, name=name, unit="g", sale_kind="pack",
                        pack_qty=Decimal(pack_qty), **kw)


def make_observation(store_id: int = 1, sku: str = "100",
                     price_kopecks: int = 9999, **kw) -> PriceObservation:
    defaults = dict(
        store_id=store_id, sku=sku, observed_at=NOW, source="mcp",
        price_kopecks=price_kopecks, price_kind="regular",
        loyalty_applicable=False, idempotency_key=f"key-{store_id}-{sku}",
        product_snapshot=make_product(sku=sku),
    )
    defaults.update(kw)
    return PriceObservation(**defaults)


def make_snapshot(observations=None, mappings=None, store_id: int = 1,
                  **kw) -> PriceSnapshot:
    defaults = dict(
        id="snap1", as_of=NOW, shopping_date=date(2026, 12, 6),
        store_context=make_store(store_id),
        observations=observations if observations is not None else [make_observation()],
        mappings=mappings if mappings is not None else [
            {"ingredient_id": 1, "store_id": store_id, "sku": "100",
             "status": "confirmed"}
        ],
    )
    defaults.update(kw)
    return PriceSnapshot(**defaults)


def make_entry(
    day: int = 0, meal: str = "zavtrak", meal_index: int = 0,
    recipe_id: int = 1, kcal: str = "600", **kw,
) -> MenuEntry:
    """Synthetic-приём с порциями на двух участников фабрики."""
    portions = [
        Portion(member_id=member_id, servings=Decimal("1.5"),
                weight_g=Decimal("450"), nutrients=nutrients(kcal))
        for member_id in ("m1", "m2")
    ]
    defaults = dict(
        day=day, meal=meal, meal_index=meal_index, recipe_id=recipe_id, recipe_revision=1,
        recipe_scale=Decimal("0.75"), cooked_servings=Decimal("3"),
        unused_servings=Decimal("0"),
        portions=portions,
        ingredients=[MenuEntryIngredient(ingredient_id=1, quantity=Decimal("150"), unit="g")],
        total_min=30, active_min=15,
    )
    defaults.update(kw)
    return MenuEntry(**defaults)


def make_plan(request: MenuRequest | None = None, n_entries: int | None = None) -> MenuPlan:
    """Полный synthetic-план по слотам запроса (включая перекусы)."""
    request = request or make_request()
    recipe = make_recipe()
    entries = []
    for day in range(request.duration_days):
        for meal, meal_index in request.slot_specs:
            entries.append(make_entry(
                day=day, meal=meal, meal_index=meal_index, recipe_id=recipe.id,
                ingredients=[
                    MenuEntryIngredient(ingredient_id=1, quantity=Decimal("150"), unit="g")
                ],
            ))
    quote = BasketQuote(
        items=[QuoteItem(
            ingredient_id=1, sku="100", name="Овсянка 900г", department="бакалея",
            unit="g", needed_qty=Decimal("3150"), purchase_qty=Decimal("3600"),
            package_count=4, sale_kind="pack", leftover_qty=Decimal("450"),
            cost_kopecks=39996, observation_id="1", price_kind="regular",
        )],
        known_total_kopecks=39996, total_kopecks=39996,
        budget_kopecks=request.budget_kopecks,
        limit_kopecks=request.budget_kopecks * 115 // 100,
        budget_status="within_budget", price_snapshot_id="snap1",
    )
    return MenuPlan(
        week_key=request.week_key, revision=1, request_snapshot=request,
        recipe_snapshots=[RecipeSnapshot(
            recipe=recipe,
            ingredients={1: make_ingredient()},
            tools={"stove": {"id": "stove", "name": "Плита", "kind": "appliance"},
                   "pot": {"id": "pot", "name": "Кастрюля", "kind": "utensil"}},
        )],
        price_snapshot=make_snapshot(),
        entries=entries, basket_quote=quote,
        validation=ValidationResult(ok=True),
        provenance=Provenance(algorithm_version="1", seed=42, input_hash="abc"),
        created_at=NOW,
    )
