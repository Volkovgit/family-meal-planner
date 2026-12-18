"""Тесты калькулятора закупки. Все фикстуры synthetic, офлайн."""
from __future__ import annotations

from datetime import UTC, date, datetime, timedelta
from decimal import Decimal

import pytest

from app.services.contracts import (
    Coordinates,
    Ingredient,
    IngredientMapping,
    IngredientNeed,
    OnHandItem,
    PriceObservation,
    PriceSnapshot,
    PurchasePolicy,
    QuotePolicy,
    StoreContext,
    StoreProduct,
)
from app.services.planner.validate import validate_menu
from app.services.shopping import quote
from app.services.shopping.requirements import (
    build_shopping_list,
    describe_quantity_problem,
    units_convertible,
    unresolved_reasons,
)
from tests.factories import make_plan, make_request

D = Decimal
SHOPPING_DATE = date(2026, 12, 5)
AS_OF = datetime(2026, 12, 1, 12, 0, 0, tzinfo=UTC)


def make_ingredient(
    iid: int,
    name: str = "ing",
    unit: str = "g",
    department: str = "бакалея",
    not_purchased_reason: str | None = None,
    density: Decimal | None = None,
    grams_per_piece: Decimal | None = None,
) -> Ingredient:
    policy = (
        PurchasePolicy(kind="not_purchased", reason=not_purchased_reason)
        if not_purchased_reason
        else PurchasePolicy()
    )
    return Ingredient(
        id=iid,
        name=name,
        unit=unit,
        department=department,
        purchase_policy=policy,
        density_g_per_ml=density,
        grams_per_piece=grams_per_piece,
    )


def make_product(
    sku: str,
    unit: str = "g",
    sale_kind: str = "pack",
    pack_qty: Decimal | None = D("100"),
    price_basis_qty: Decimal | None = None,
    min_qty: Decimal | None = None,
    step_qty: Decimal | None = None,
) -> StoreProduct:
    return StoreProduct(
        sku=sku,
        name=f"product {sku}",
        unit=unit,
        sale_kind=sale_kind,
        pack_qty=pack_qty if sale_kind == "pack" else None,
        price_basis_qty=price_basis_qty,
        min_qty=min_qty,
        step_qty=step_qty,
    )


def make_obs(
    sku: str,
    price: int,
    product: StoreProduct,
    source: str = "mcp",
    price_kind: str = "regular",
    loyalty_applicable: bool = False,
    observed_at: datetime = AS_OF,
    valid_until: date | None = None,
    available: bool = True,
    key: str | None = None,
) -> PriceObservation:
    return PriceObservation(
        store_id=1,
        sku=sku,
        observed_at=observed_at,
        valid_until=valid_until,
        source=source,
        price_kopecks=price,
        price_kind=price_kind,
        loyalty_applicable=loyalty_applicable,
        available=available,
        product_snapshot=product,
        idempotency_key=key or f"{sku}-{source}-{price}",
    )


def make_snapshot(
    obs: list[PriceObservation],
    mappings: list[IngredientMapping],
    max_age_days: int = 7,
) -> PriceSnapshot:
    return PriceSnapshot(
        id="snap-1",
        as_of=AS_OF,
        shopping_date=SHOPPING_DATE,
        max_age_days=max_age_days,
        store_context=StoreContext(
            id=1,
            chain="chain",
            external_store_id="ext-1",
            address="addr",
            coordinates=Coordinates(latitude=D("55.0"), longitude=D("37.0")),
            channel="offline",
            resolution_source="manual",
            resolved_at=AS_OF,
        ),
        observations=obs,
        mappings=mappings,
    )


def mapping(iid: int, sku: str, status: str = "confirmed") -> IngredientMapping:
    return IngredientMapping(
        ingredient_id=iid, store_id=1, sku=sku, status=status
    )


def need(iid: int, qty: str, unit: str = "g") -> IngredientNeed:
    return IngredientNeed(ingredient_id=iid, quantity=D(qty), unit=unit)


def policy(budget: int = 100_000, **kw: object) -> QuotePolicy:
    return QuotePolicy(budget_kopecks=budget, **kw)


# ------------------------------------------------------------------ фасовка


def test_pack_ceil_eggs() -> None:
    """11 яиц, упаковка 10 → 2 упаковки. (synthetic)"""
    ing = make_ingredient(1, "яйца", unit="pcs")
    prod = make_product("eggs10", unit="pcs", pack_qty=D("10"))
    snap = make_snapshot([make_obs("eggs10", 9000, prod)], [mapping(1, "eggs10")])
    q = quote([need(1, "11", "pcs")], snap, policy(), {1: ing})
    (item,) = q.items
    assert item.package_count == 2
    assert item.purchase_qty == D("20")
    assert item.cost_kopecks == 18_000
    assert item.leftover_qty == D("9")
    assert q.total_kopecks == 18_000


def test_pack_ceil_milk() -> None:
    """2.7 л при пакете 0.9 л → 3 пакета. (synthetic)"""
    ing = make_ingredient(1, "молоко", unit="ml", department="молочка")
    prod = make_product("milk09", unit="ml", pack_qty=D("900"))
    snap = make_snapshot([make_obs("milk09", 8000, prod)], [mapping(1, "milk09")])
    q = quote([need(1, "2700", "ml")], snap, policy(), {1: ing})
    (item,) = q.items
    assert item.package_count == 3
    assert item.purchase_qty == D("2700")
    assert item.cost_kopecks == 24_000
    assert item.leftover_qty == D("0")


def test_weighed_step() -> None:
    """Развес с шагом: need 230 г, шаг 100 г, min 100 г, база 100 г. (synthetic)"""
    ing = make_ingredient(1, "сыр", unit="g")
    prod = make_product(
        "cheese",
        sale_kind="weighed",
        pack_qty=None,
        price_basis_qty=D("100"),
        min_qty=D("100"),
        step_qty=D("100"),
    )
    snap = make_snapshot([make_obs("cheese", 12_000, prod)], [mapping(1, "cheese")])
    q = quote([need(1, "230")], snap, policy(), {1: ing})
    (item,) = q.items
    assert item.purchase_qty == D("300")
    assert item.cost_kopecks == 36_000  # 300*12000/100
    assert item.leftover_qty == D("70")


def test_weighed_min_qty_and_ceil_cost() -> None:
    """min_qty доминирует; cost округляется вверх до копейки. (synthetic)"""
    ing = make_ingredient(1, "кура", unit="g", department="мясо-рыба")
    prod = make_product(
        "chicken",
        sale_kind="weighed",
        pack_qty=None,
        price_basis_qty=D("1000"),
        min_qty=D("500"),
        step_qty=D("100"),
    )
    # цена 33333 коп/кг → 500 г = 16666.5 → ceil 16667
    snap = make_snapshot([make_obs("chicken", 33_333, prod)], [mapping(1, "chicken")])
    q = quote([need(1, "300")], snap, policy(), {1: ing})
    (item,) = q.items
    assert item.purchase_qty == D("500")
    assert item.cost_kopecks == 16_667


def test_weighed_incompatible_grid_is_missing() -> None:
    """min_qty не кратен step_qty → ошибка данных, позиция в missing. (synthetic)"""
    ing = make_ingredient(1)
    prod = make_product(
        "bad",
        sale_kind="weighed",
        pack_qty=None,
        price_basis_qty=D("100"),
        min_qty=D("150"),
        step_qty=D("100"),
    )
    snap = make_snapshot([make_obs("bad", 1000, prod)], [mapping(1, "bad")])
    q = quote([need(1, "100")], snap, policy(), {1: ing})
    assert q.items == []
    assert q.missing == [1]
    assert q.total_kopecks is None
    assert q.budget_status == "unknown"


def test_zero_need_no_purchase() -> None:
    """Нулевая потребность → 0 без покупки. (synthetic)"""
    ing = make_ingredient(1)
    prod = make_product("p", pack_qty=D("10"))
    snap = make_snapshot([make_obs("p", 5000, prod)], [mapping(1, "p")])
    q = quote([need(1, "0")], snap, policy(), {1: ing})
    (item,) = q.items
    assert item.package_count == 0
    assert item.purchase_qty == D("0")
    assert item.cost_kopecks == 0
    assert q.total_kopecks == 0


def test_duplicate_needs_aggregated() -> None:
    """Один ингредиент в нескольких блюдах суммируется. (synthetic)"""
    ing = make_ingredient(1)
    prod = make_product("p", pack_qty=D("100"))
    snap = make_snapshot([make_obs("p", 1000, prod)], [mapping(1, "p")])
    q = quote([need(1, "60"), need(1, "50"), need(1, "40")], snap, policy(), {1: ing})
    (item,) = q.items
    assert item.needed_qty == D("150")
    assert item.package_count == 2


# ------------------------------------------------------------------ дома / непокупные


def test_on_hand_enough_no_price_needed() -> None:
    """on_hand без цены не требует покупки и не ломает total. (synthetic)"""
    ing1 = make_ingredient(1, "соль")
    ing2 = make_ingredient(2, "крупа")
    prod = make_product("p2", pack_qty=D("100"))
    snap = make_snapshot([make_obs("p2", 2000, prod)], [mapping(2, "p2")])
    pol = policy(
        on_hand=[OnHandItem(ingredient_id=1, enough=True, confirmed_for_qty=D("500"), unit="g")]
    )
    q = quote([need(1, "100"), need(2, "100")], snap, pol, {1: ing1, 2: ing2})
    assert [h.ingredient_id for h in q.home_items] == [1]
    assert q.home_items[0].confirmation_status == "confirmed"
    assert q.home_confirmation_pending is False
    assert len(q.items) == 1
    assert q.total_kopecks == 2000
    assert q.budget_status == "within_budget"


def test_on_hand_pending() -> None:
    """Неподтверждённый on_hand → pending, home_confirmation_pending=True. (synthetic)"""
    ing = make_ingredient(1)
    pol = policy(on_hand=[OnHandItem(ingredient_id=1, enough=True, unit="g")])
    q = quote([need(1, "100")], make_snapshot([], []), pol, {1: ing})
    (home,) = q.home_items
    assert home.confirmation_status == "pending"
    assert q.home_confirmation_pending is True


def test_on_hand_outdated() -> None:
    """Подтверждено меньше, чем нужно → outdated + pending-флаг. (synthetic)"""
    ing = make_ingredient(1)
    pol = policy(
        on_hand=[OnHandItem(ingredient_id=1, enough=True, confirmed_for_qty=D("100"), unit="g")]
    )
    q = quote([need(1, "150")], make_snapshot([], []), pol, {1: ing})
    (home,) = q.home_items
    assert home.confirmation_status == "outdated"
    assert q.home_confirmation_pending is True


def test_on_hand_not_enough_buys() -> None:
    """enough=False → обычная покупка. (synthetic)"""
    ing = make_ingredient(1)
    prod = make_product("p", pack_qty=D("100"))
    snap = make_snapshot([make_obs("p", 1000, prod)], [mapping(1, "p")])
    pol = policy(on_hand=[OnHandItem(ingredient_id=1, enough=False, unit="g")])
    q = quote([need(1, "100")], snap, pol, {1: ing})
    assert q.home_items == []
    assert len(q.items) == 1


def test_not_purchased_with_reason() -> None:
    """Вода — непокупной ресурс, без цены, с причиной. (synthetic)"""
    ing = make_ingredient(1, "вода", unit="ml", not_purchased_reason="вода из крана")
    q = quote([need(1, "2000", "ml")], make_snapshot([], []), policy(), {1: ing})
    (np,) = q.not_purchased
    assert np.reason == "вода из крана"
    assert np.needed_qty == D("2000")
    assert q.items == []
    assert q.total_kopecks == 0
    assert q.budget_status == "within_budget"


# ------------------------------------------------------------------ цены


def test_manual_price_preferred_over_automatic() -> None:
    """Ручная цена приоритетнее автоматической до valid_until. (synthetic)"""
    ing = make_ingredient(1)
    prod = make_product("p", pack_qty=D("100"))
    auto = make_obs("p", 1000, prod)
    manual = make_obs(
        "p", 800, prod, source="manual", price_kind="manual", valid_until=date(2026, 12, 31)
    )
    snap = make_snapshot([auto, manual], [mapping(1, "p")])
    q = quote([need(1, "100")], snap, policy(), {1: ing})
    (item,) = q.items
    assert item.price_kind == "manual"
    assert item.cost_kopecks == 800


def test_expired_manual_falls_back_to_automatic() -> None:
    """Просроченная ручная → автоматическая. (synthetic)"""
    ing = make_ingredient(1)
    prod = make_product("p", pack_qty=D("100"))
    auto = make_obs("p", 1000, prod)
    manual = make_obs(
        "p", 800, prod, source="manual", price_kind="manual", valid_until=date(2026, 11, 30)
    )
    snap = make_snapshot([auto, manual], [mapping(1, "p")])
    q = quote([need(1, "100")], snap, policy(), {1: ing})
    (item,) = q.items
    assert item.price_kind == "regular"
    assert item.cost_kopecks == 1000
    assert q.stale == []


def test_stale_automatic_price() -> None:
    """Устаревшая автоматическая цена → stale, total=None. (synthetic)"""
    ing = make_ingredient(1)
    prod = make_product("p", pack_qty=D("100"))
    old = make_obs("p", 1000, prod, observed_at=datetime(2026, 11, 20, 10, 0, 0, tzinfo=UTC))
    snap = make_snapshot([old], [mapping(1, "p")], max_age_days=7)
    q = quote([need(1, "100")], snap, policy(), {1: ing})
    assert q.items == []
    assert q.stale == [1]
    assert q.total_kopecks is None
    assert q.budget_status == "unknown"
    assert q.known_total_kopecks == 0


def test_missing_price_known_total() -> None:
    """missing → total=None, budget_status=unknown, known_total подписан. (synthetic)"""
    ing1 = make_ingredient(1, "рис")
    ing2 = make_ingredient(2, "гречка")
    prod = make_product("p1", pack_qty=D("100"))
    snap = make_snapshot([make_obs("p1", 3000, prod)], [mapping(1, "p1")])
    q = quote([need(1, "100"), need(2, "100")], snap, policy(), {1: ing1, 2: ing2})
    assert q.missing == [2]
    assert q.total_kopecks is None
    assert q.budget_status == "unknown"
    assert q.known_total_kopecks == 3000
    assert q.overrun_kopecks == 0


def test_unconfirmed_mapping_not_used() -> None:
    """Только confirmed mapping даёт цену. (synthetic)"""
    ing = make_ingredient(1)
    prod = make_product("p", pack_qty=D("100"))
    snap = make_snapshot([make_obs("p", 1000, prod)], [mapping(1, "p", status="candidate")])
    q = quote([need(1, "100")], snap, policy(), {1: ing})
    assert q.missing == [1]


def test_unavailable_observation_skipped() -> None:
    """available=False пропускается → missing. (synthetic)"""
    ing = make_ingredient(1)
    prod = make_product("p", pack_qty=D("100"))
    snap = make_snapshot([make_obs("p", 1000, prod, available=False)], [mapping(1, "p")])
    q = quote([need(1, "100")], snap, policy(), {1: ing})
    assert q.missing == [1]


def test_loyalty_price_with_card() -> None:
    """loyalty_card_enabled + loyalty_applicable → цена с картой допустима. (synthetic)"""
    ing = make_ingredient(1)
    prod = make_product("p", pack_qty=D("100"))
    obs = make_obs("p", 900, prod, price_kind="loyalty", loyalty_applicable=True)
    snap = make_snapshot([obs], [mapping(1, "p")])
    q = quote([need(1, "100")], snap, policy(loyalty_card_enabled=True), {1: ing})
    assert q.items[0].price_kind == "loyalty"
    assert q.items[0].cost_kopecks == 900


def test_loyalty_price_without_card_is_missing() -> None:
    """loyalty-цена без карты неприменима → missing. (synthetic)"""
    ing = make_ingredient(1)
    prod = make_product("p", pack_qty=D("100"))
    obs = make_obs("p", 900, prod, price_kind="loyalty", loyalty_applicable=True)
    snap = make_snapshot([obs], [mapping(1, "p")])
    q = quote([need(1, "100")], snap, policy(loyalty_card_enabled=False), {1: ing})
    assert q.missing == [1]


# ------------------------------------------------------------------ выбор фасовки


def test_cheapest_pack_wins() -> None:
    """Минимальный полный cost выигрывает. (synthetic)"""
    ing = make_ingredient(1)
    small = make_product("a-small", pack_qty=D("100"))
    big = make_product("b-big", pack_qty=D("250"))
    snap = make_snapshot(
        [make_obs("a-small", 1000, small), make_obs("b-big", 2000, big)],
        [mapping(1, "a-small"), mapping(1, "b-big")],
    )
    # need 200: small = 2*1000=2000, big = 1*2000=2000, leftover 0 vs 50 → small
    q = quote([need(1, "200")], snap, policy(), {1: ing})
    assert q.items[0].sku == "a-small"
    # need 300: small = 3*1000=3000, big = 2*2000=4000 → small дешевле
    q2 = quote([need(1, "300")], snap, policy(), {1: ing})
    assert q2.items[0].sku == "a-small"
    assert q2.items[0].cost_kopecks == 3000


def test_tie_breaks_by_leftover_then_sku() -> None:
    """Равный cost → меньший остаток → лексикографический SKU. (synthetic)"""
    ing = make_ingredient(1)
    p100 = make_product("b-100", pack_qty=D("100"))
    p250 = make_product("a-250", pack_qty=D("250"))
    # need 250: b-100 = 3 уп * 2000 = 6000, остаток 50; a-250 = 1*5000, остаток 0
    # cost разный (6000 vs 5000) — a-250 дешевле. Для tie подберём цены равные:
    snap2 = make_snapshot(
        [make_obs("b-100", 2500, p100), make_obs("a-250", 7500, p250)],
        [mapping(1, "b-100"), mapping(1, "a-250")],
    )
    q = quote([need(1, "250")], snap2, policy(), {1: ing})
    (item,) = q.items
    assert item.cost_kopecks == 7500
    assert item.sku == "a-250"  # меньший leftover (0 против 50)
    # полный tie: одинаковый cost и leftover → стабильный лексикографический SKU
    snap3 = make_snapshot(
        [make_obs("b-sku", 1000, make_product("b-sku", pack_qty=D("100"))),
         make_obs("a-sku", 1000, make_product("a-sku", pack_qty=D("100")))],
        [mapping(1, "b-sku"), mapping(1, "a-sku")],
    )
    q3 = quote([need(1, "100")], snap3, policy(), {1: ing})
    assert q3.items[0].sku == "a-sku"


# ------------------------------------------------------------------ конверсии


def test_ml_to_g_via_density() -> None:
    """Конверсия ml→g по плотности справочника. (synthetic)"""
    ing = make_ingredient(1, "масло", unit="ml", density=D("0.92"))
    prod = make_product("oil", unit="g", pack_qty=D("500"))
    snap = make_snapshot([make_obs("oil", 15000, prod)], [mapping(1, "oil")])
    q = quote([need(1, "500", "ml")], snap, policy(), {1: ing})
    (item,) = q.items
    assert item.needed_qty == D("460")  # потребность в unit покупного товара
    assert item.unit == "g"
    assert item.purchase_qty == D("500")  # 500*0.92=460 → 1 упаковка 500 г
    assert item.leftover_qty == D("40")  # 500 - 460
    assert item.cost_kopecks == 15_000


def test_pcs_to_g_via_grams_per_piece() -> None:
    """Конверсия pcs→g по grams_per_piece. (synthetic)"""
    ing = make_ingredient(1, "картофель", unit="pcs", grams_per_piece=D("150"))
    prod = make_product(
        "potato",
        sale_kind="weighed",
        pack_qty=None,
        price_basis_qty=D("1000"),
        min_qty=D("100"),
        step_qty=D("100"),
    )
    snap = make_snapshot([make_obs("potato", 8000, prod)], [mapping(1, "potato")])
    q = quote([need(1, "4", "pcs")], snap, policy(), {1: ing})
    (item,) = q.items
    assert item.purchase_qty == D("600")  # 4*150=600 г
    assert item.cost_kopecks == 4800


@pytest.mark.parametrize(
    ("catalog_unit", "density", "grams_per_piece", "unit", "expected"),
    [
        ("g", None, None, "g", True),
        ("g", None, None, "ml", False),
        ("g", D("0.9"), None, "ml", True),
        ("g", None, D("100"), "pcs", True),
        ("g", D("0.9"), None, "pcs", False),
        ("ml", D("0.9"), None, "g", True),
        ("ml", None, None, "g", False),
        ("ml", None, D("100"), "pcs", False),
        ("ml", D("0.9"), D("100"), "pcs", True),
        ("pcs", None, D("100"), "g", True),
        ("pcs", D("0.9"), None, "ml", False),
        ("pcs", D("0.9"), D("100"), "ml", True),
        ("g", D("0.9"), D("100"), "kg", False),
    ],
)
def test_units_convertible_truth_table(
    catalog_unit: str,
    density: Decimal | None,
    grams_per_piece: Decimal | None,
    unit: str,
    expected: bool,
) -> None:
    """Единица рецепта переводима только при нужных коэффициентах. (synthetic)"""
    ingredient = make_ingredient(
        1, unit=catalog_unit, density=density, grams_per_piece=grams_per_piece,
    )
    assert units_convertible(ingredient, unit) is expected


def test_missing_conversion_coefficient_is_missing() -> None:
    """Нет коэффициента конверсии → missing, не догадка. (synthetic)"""
    ing = make_ingredient(1, "масло", unit="ml")  # density=None
    prod = make_product("oil", unit="g", pack_qty=D("500"))
    snap = make_snapshot([make_obs("oil", 15000, prod)], [mapping(1, "oil")])
    q = quote([need(1, "500", "ml")], snap, policy(), {1: ing})
    assert q.items == []
    assert q.missing == [1]
    assert q.budget_status == "unknown"


# ------------------------------------------------------------------ бюджет


def _snapshot_with_cost(cost: int) -> tuple[PriceSnapshot, dict[int, Ingredient]]:
    ing = make_ingredient(1)
    prod = make_product("p", pack_qty=D("100"))
    return make_snapshot([make_obs("p", cost, prod)], [mapping(1, "p")]), {1: ing}


def test_budget_boundary_B_exact() -> None:
    """total == B → within_budget; total == B+1 → within_allowance. (synthetic)"""
    snap, ings = _snapshot_with_cost(10_000)
    q = quote([need(1, "100")], snap, policy(budget=10_000), ings)
    assert q.total_kopecks == 10_000
    assert q.budget_status == "within_budget"
    assert q.overrun_kopecks == 0

    snap2, ings2 = _snapshot_with_cost(10_001)
    q2 = quote([need(1, "100")], snap2, policy(budget=10_000), ings2)
    assert q2.budget_status == "within_allowance"
    assert q2.overrun_kopecks == 1


def test_budget_limit_floor_and_boundary() -> None:
    """limit=floor(B*1.15) точно до копейки, включая floor при 15%. (synthetic)"""
    # B=9999 → limit=floor(9999*115/100)=floor(11498.85)=11498
    snap, ings = _snapshot_with_cost(11_498)
    q = quote([need(1, "100")], snap, policy(budget=9999), ings)
    assert q.limit_kopecks == 11_498
    assert q.budget_status == "within_allowance"  # total == limit
    assert q.overrun_kopecks == 11_498 - 9999

    snap2, ings2 = _snapshot_with_cost(11_499)
    q2 = quote([need(1, "100")], snap2, policy(budget=9999), ings2)
    assert q2.budget_status == "over_limit"
    assert q2.overrun_kopecks == 11_499 - 9999


def test_budget_pct_15_boundary() -> None:
    """B=10000, pct=15 → limit=11500; 11500 ok, 11501 over. (synthetic)"""
    snap, ings = _snapshot_with_cost(11_500)
    q = quote([need(1, "100")], snap, policy(budget=10_000, budget_overrun_pct=15), ings)
    assert q.limit_kopecks == 11_500
    assert q.budget_status == "within_allowance"
    snap2, ings2 = _snapshot_with_cost(11_501)
    q2 = quote([need(1, "100")], snap2, policy(budget=10_000, budget_overrun_pct=15), ings2)
    assert q2.budget_status == "over_limit"


# ------------------------------------------------------------------ сортировка / прочее


def test_department_sorting() -> None:
    """Сортировка items по отделам в заданном порядке, внутри — по имени. (synthetic)"""
    ings = {
        1: make_ingredient(1, "хлеб", department="хлеб-выпечка"),
        2: make_ingredient(2, "яблоко", department="овощи-фрукты"),
        3: make_ingredient(3, "яйца", department="бакалея"),
        4: make_ingredient(4, "ананас", department="бакалея"),
    }
    obs = []
    maps = []
    for iid, sku in [(1, "s1"), (2, "s2"), (3, "s3"), (4, "s4")]:
        obs.append(make_obs(sku, 100, make_product(sku, pack_qty=D("1"))))
        maps.append(mapping(iid, sku))
    snap = make_snapshot(obs, maps)
    q = quote([need(i, "1") for i in (4, 3, 2, 1)], snap, policy(), ings)
    assert [(i.department, i.name) for i in q.items] == [
        ("хлеб-выпечка", "хлеб"),
        ("овощи-фрукты", "яблоко"),
        ("бакалея", "ананас"),
        ("бакалея", "яйца"),
    ]


def test_metadata_and_determinism() -> None:
    """calculation_version, price_snapshot_id; повторный расчёт идентичен. (synthetic)"""
    snap, ings = _snapshot_with_cost(1000)
    q1 = quote([need(1, "100")], snap, policy(), ings)
    q2 = quote([need(1, "100")], snap, policy(), ings)
    assert q1.calculation_version == "1"
    assert q1.price_snapshot_id == "snap-1"
    assert q1.model_dump() == q2.model_dump()


def test_mixed_need_units_convert_before_aggregation() -> None:
    ing = make_ingredient(1, unit="ml", density=D("0.5"))
    product = make_product("oil", unit="ml", pack_qty=D("100"))
    snapshot = make_snapshot([make_obs("oil", 1000, product)], [mapping(1, "oil")])
    result = quote([need(1, "100", "g"), need(1, "100", "ml")], snapshot, policy(), {1: ing})
    assert result.items[0].needed_qty == D("300")
    assert result.total_kopecks == 3000
    unknown = quote(
        [need(1, "100", "g"), need(1, "100", "ml")], snapshot, policy(),
        {1: make_ingredient(1, unit="ml")},
    )
    assert unknown.total_kopecks is None
    assert unknown.missing == [1]


def test_shared_sku_aliases_buy_one_common_pack() -> None:
    product = make_product("shared", pack_qty=D("100"))
    snapshot = make_snapshot(
        [make_obs("shared", 1000, product)], [mapping(1, "shared"), mapping(2, "shared")],
    )
    result = quote(
        [need(1, "40"), need(2, "50")], snapshot, policy(),
        {1: make_ingredient(1, "мука"), 2: make_ingredient(2, "мука пшеничная")},
    )
    assert result.total_kopecks == 1000
    assert result.items[0].needed_qty == D("90")
    assert result.items[0].leftover_qty == D("10")


def test_future_same_day_prices_never_enter_snapshot_quote() -> None:
    product = make_product("p")
    current = make_obs("p", 1000, product)
    for source, kind in (("mcp", "regular"), ("manual", "manual")):
        future = make_obs(
            "p", 1, product, source=source, price_kind=kind,
            observed_at=AS_OF + timedelta(seconds=1),
        )
        snapshot = make_snapshot([current, future], [mapping(1, "p")])
        result = quote([need(1, "100")], snapshot, policy(), {1: make_ingredient(1)})
        assert result.total_kopecks == 1000


def test_expired_promo_and_unconfirmed_price_do_not_cover_budget() -> None:
    product = make_product("p")
    expired = make_obs("p", 1000, product, valid_until=SHOPPING_DATE - timedelta(days=1))
    result = quote(
        [need(1, "100")], make_snapshot([expired], [mapping(1, "p")]),
        policy(), {1: make_ingredient(1)},
    )
    assert result.total_kopecks is None
    assert result.stale == [1]
    ambiguous = make_obs("p", 1000, product).model_copy(update={"applicability_confirmed": False})
    result = quote(
        [need(1, "100")], make_snapshot([ambiguous], [mapping(1, "p")]),
        policy(), {1: make_ingredient(1)},
    )
    assert result.total_kopecks is None


def test_product_composition_restrictions_cannot_be_overridden_by_mapping() -> None:
    for product, restriction in (
        (make_product("p"), policy(allergen_exclusions=["milk"])),
        (make_product("p").model_copy(update={
            "composition_reviewed": True, "allergens": ["milk"],
        }), policy(allergen_exclusions=["milk"])),
        (make_product("p").model_copy(update={
            "composition_reviewed": True, "diet_tags": ["vegetarian"],
        }), policy(diet="vegan")),
    ):
        result = quote(
            [need(1, "100")], make_snapshot([make_obs("p", 1000, product)], [mapping(1, "p")]),
            restriction, {1: make_ingredient(1)},
        )
        assert result.missing == [1]
        assert result.total_kopecks is None


def test_home_confirmation_uses_its_own_unit() -> None:
    ing = make_ingredient(1, unit="g", density=D("0.5"))
    result = quote(
        [need(1, "100")], make_snapshot([], []),
        policy(on_hand=[OnHandItem(
            ingredient_id=1, enough=True, unit="ml", confirmed_for_qty=D("100"),
        )]), {1: ing},
    )
    assert result.home_items[0].confirmation_status == "outdated"
    assert result.home_items[0].confirmed_for_qty == D("50")


def test_latest_unavailable_sku_does_not_reuse_older_in_stock_price() -> None:
    product = make_product("p")
    previous = make_obs("p", 1000, product, observed_at=AS_OF - timedelta(hours=1))
    unavailable = make_obs("p", 1000, product, available=False)
    result = quote(
        [need(1, "100")], make_snapshot([previous, unavailable], [mapping(1, "p")]),
        policy(), {1: make_ingredient(1)},
    )
    assert result.items == []
    assert result.total_kopecks is None


def test_water_not_purchased_goes_to_resources_not_shopping_items() -> None:
    """Вода из крана — not_purchased с причиной, а не позиция «Купить». (synthetic)"""
    water = make_ingredient(
        1, "Вода водопроводная", unit="ml", department="прочее",
        not_purchased_reason="вода из крана",
    )
    shopping = build_shopping_list([need(1, "1055.25", "ml")], {1: water}, [])
    assert shopping.items == []
    assert shopping.unresolved == []
    (not_purchased,) = shopping.not_purchased
    assert not_purchased.reason == "вода из крана"
    assert not_purchased.unit == "ml"
    assert not_purchased.needed_qty == D("1055.25")


def test_missing_density_reason_names_product_and_units() -> None:
    """Без плотности объясняем, какой продукт и какой перевод не удался. (synthetic)"""
    salt = make_ingredient(9, "Соль", unit="g", density=None)
    shopping = build_shopping_list([need(9, "1.25", "ml")], {9: salt}, [])
    assert shopping.unresolved == [9]
    assert shopping.items == []
    reasons = unresolved_reasons(shopping.needs, {9: salt}, shopping.unresolved)
    assert 9 in reasons
    assert "Соль" not in reasons[9]  # имя продукта добавляет вызывающий текст
    assert "мл → г" in reasons[9]
    assert "плотность" in reasons[9]


def test_missing_grams_per_piece_reason_mentions_piece_mass() -> None:
    """pcs→g без массы штуки — причина про массу одной штуки. (synthetic)"""
    onion = make_ingredient(2, "Лук репчатый", unit="pcs")
    problem = describe_quantity_problem(onion, "ml", "pcs")
    assert "мл → шт." in problem
    assert "масса одной штуки" in problem


def test_validate_menu_reports_product_and_reason_for_unresolved() -> None:
    """В validate_menu пользователь видит продукт и причину, а не id. (synthetic)"""
    plan = make_plan()
    entry = plan.entries[0]
    entry.ingredients[0].unit = "ml"  # ингредиент 1 хранится в g, density=None
    validation = validate_menu(plan, make_request())
    issues = [i for i in validation.issues if i.code == "ingredient_data_missing"]
    assert len(issues) == 1
    message = issues[0].message
    assert "Овсянка" in message
    assert "плотность" in message
    assert "мл → г" in message
    assert "[1]" not in message
    assert "не указаны количества" not in message


def test_report_shows_unresolved_reason_instead_of_raw_id() -> None:
    """В отчёте unresolved описан словами «проверьте единицы» и причиной. (synthetic)"""
    from app.services.report import render_text

    plan = make_plan()
    plan.entries[0].ingredients[0].unit = "ml"
    text = render_text(plan)
    assert "не удалось перевести количество, проверьте единицы" in text
    assert "мл → г" in text
    assert "плотность" in text
    assert "[1]" not in text


def test_water_not_purchased_is_not_a_purchase_item_and_shop_quantity_rounds() -> None:
    """P1-02: вода не в покупках; штуки/граммы в витрине округлены вверх. (synthetic)"""
    from app.text import shop_quantity

    water = make_ingredient(
        1, "Вода водопроводная", unit="ml", department="прочее",
        not_purchased_reason="вода из крана",
    )
    shopping = build_shopping_list([need(1, "1055.25", "ml")], {1: water}, [])
    assert shopping.items == []
    assert [item.reason for item in shopping.not_purchased] == ["вода из крана"]
    # Витрина не показывает «1055,25 мл» и «0,66 шт.».
    assert shop_quantity(Decimal("1055.25"), "ml") == "1\u00a0060\u00a0мл"
    assert shop_quantity(Decimal("0.66"), "pcs") == "1\u00a0шт."


def test_missing_exclusion_names_cannot_approve_product_composition() -> None:
    product = make_product("p").model_copy(update={
        "composition_reviewed": True, "composition": "крупа, арахис",
    })
    snapshot = make_snapshot([make_obs("p", 1000, product)], [mapping(1, "p")])
    restrictions = policy(excluded_ingredient_ids=[2])
    known = quote(
        [need(1, "100")], snapshot, restrictions,
        {1: make_ingredient(1), 2: make_ingredient(2, "Орех").model_copy(update={"aliases": ["арахис"]})},
    )
    missing = quote([need(1, "100")], snapshot, restrictions, {1: make_ingredient(1)})
    for result in (known, missing):
        assert result.items == []
        assert result.missing == [1]
        assert result.total_kopecks is None
