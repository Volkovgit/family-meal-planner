"""Калькулятор закупки: чистая функция quote без БД и сети.

Реализует requirements/08-service-shopping.md:
- агрегация потребностей по ingredient_id;
- разделение на not_purchased / home_items / покупку;
- выбор цены (manual приоритетнее, свежая автоматическая, loyalty);
- фасовка pack/weighed с Decimal-точностью;
- бюджет с резервом budget_overrun_pct и статусом unknown при пробелах.
"""

from __future__ import annotations

from datetime import UTC, date, datetime, time, timedelta
from decimal import ROUND_CEILING, Decimal

from app.log import get_logger
from app.services.contracts import (
    BasketQuote,
    Ingredient,
    IngredientNeed,
    PriceObservation,
    PriceSnapshot,
    QuoteItem,
    QuotePolicy,
    StoreProduct,
)
from app.services.diets import diet_matches
from app.services.shopping.requirements import QuantityError, build_shopping_list, convert_quantity

log = get_logger(__name__)

CALCULATION_VERSION = "1"

DEPARTMENT_ORDER = [
    "хлеб-выпечка",
    "овощи-фрукты",
    "мясо-рыба",
    "молочка",
    "бакалея",
    "заморозка",
    "прочее",
]

_ZERO = Decimal(0)


def _ceil_div(a: Decimal, b: Decimal) -> int:
    """ceil(a / b) для Decimal b > 0."""
    return int((a / b).to_integral_value(rounding=ROUND_CEILING))


def _price_allowed(obs: PriceObservation, loyalty_card_enabled: bool) -> bool:
    """Применимость цены с учётом карты лояльности."""
    if not obs.applicability_confirmed:
        return False
    if obs.price_kind == "loyalty":
        return loyalty_card_enabled and obs.loyalty_applicable
    # regular без скидки и manual допустимы всегда
    return not (obs.price_kind == "manual" and obs.loyalty_applicable) or loyalty_card_enabled


def _select_observation(
    observations: list[PriceObservation],
    prices: PriceSnapshot,
    loyalty_card_enabled: bool,
    as_of: datetime,
) -> tuple[PriceObservation | None, bool]:
    """Выбор цены для sku. Возвращает (observation, had_stale_candidate)."""
    known = [o for o in observations if o.observed_at <= as_of]
    if known and not max(known, key=lambda o: (o.observed_at, o.idempotency_key)).available:
        return None, False
    shopping_date = prices.shopping_date
    manual: list[PriceObservation] = []
    automatic: list[PriceObservation] = []
    stale_candidate = False
    for obs in observations:
        if not obs.available:
            continue
        if not _price_allowed(obs, loyalty_card_enabled):
            continue
        if obs.observed_at > as_of:
            continue
        fresh = obs.observed_at.date() + timedelta(days=prices.max_age_days) >= shopping_date
        if obs.valid_until is not None and obs.valid_until < shopping_date:
            stale_candidate = True
            continue
        if obs.source == "manual" and obs.price_kind == "manual":
            if obs.valid_until is not None or fresh:
                manual.append(obs)
            else:
                stale_candidate = True
            continue
        # автоматическая цена: свежесть и не из будущего
        not_future = obs.observed_at <= as_of
        if fresh and not_future:
            automatic.append(obs)
        elif not not_future:
            continue  # будущая цена — не кандидат и не «устаревшая»
        else:
            stale_candidate = True
    # ручная приоритетнее автоматической; внутри группы — самая свежая, стабильно по ключу
    for group in (manual, automatic):
        if group:
            group.sort(key=lambda o: (o.observed_at, o.idempotency_key), reverse=True)
            return group[0], stale_candidate
    return None, stale_candidate


def _package(
    product: StoreProduct, need: Decimal, price_kopecks: int
) -> tuple[int, Decimal, int, Decimal]:
    """Фасовка. Возвращает (package_count, purchase_qty, cost_kopecks, leftover)."""
    if product.sale_kind == "pack":
        assert product.pack_qty is not None  # гарантировано валидатором StoreProduct
        count = _ceil_div(need, product.pack_qty) if need > 0 else 0
        purchase_qty = count * product.pack_qty
        return count, purchase_qty, count * price_kopecks, purchase_qty - need
    # weighed
    assert (
        product.min_qty is not None
        and product.step_qty is not None
        and product.price_basis_qty is not None
    )
    if need <= 0:
        return 0, _ZERO, 0, _ZERO
    if product.min_qty % product.step_qty != 0:
        raise QuantityError(
            f"несовместимая сетка развеса sku={product.sku}: "
            f"min_qty={product.min_qty} не кратен step_qty={product.step_qty}"
        )
    steps = _ceil_div(need, product.step_qty)
    purchase_qty = max(product.min_qty, steps * product.step_qty)
    cost = int(
        (purchase_qty * price_kopecks / product.price_basis_qty).to_integral_value(
            rounding=ROUND_CEILING
        )
    )
    return steps, purchase_qty, cost, purchase_qty - need


def _best_purchase(
    ingredient_id: int,
    needed_qty: Decimal,
    ingredient: Ingredient | None,
    prices: PriceSnapshot,
    loyalty_card_enabled: bool,
    as_of: datetime,
    policy: QuotePolicy,
    excluded_names: set[str],
) -> tuple[QuoteItem | None, str | None]:
    """Выбор лучшего confirmed SKU. Возвращает (item, problem).

    problem: None при успехе, иначе 'missing' или 'stale'.
    """
    store_id = prices.store_context.id
    confirmed_skus = {
        m.sku
        for m in prices.mappings
        if m.ingredient_id == ingredient_id
        and m.store_id == store_id
        and m.status == "confirmed"
    }
    candidates: list[tuple[int, Decimal, str, QuoteItem]] = []
    had_stale = False
    if ingredient is None or ingredient_id in policy.excluded_ingredient_ids:
        return None, "missing"
    if set(ingredient.allergens).intersection(policy.allergen_exclusions):
        return None, "missing"
    for sku in sorted(confirmed_skus):
        obs_list = [
            o
            for o in prices.observations
            if o.sku == sku and o.store_id == store_id
        ]
        obs, stale = _select_observation(obs_list, prices, loyalty_card_enabled, as_of)
        had_stale = had_stale or stale
        if obs is None:
            continue
        product = obs.product_snapshot
        if product is None or product.sku != sku:
            log.warning("наблюдение без product_snapshot: sku=%s", sku)
            continue
        if not _product_safe(product, policy, excluded_names):
            continue
        try:
            need_in_product_unit = convert_quantity(
                needed_qty, ingredient.unit, product.unit, ingredient
            )
            count, purchase_qty, cost, leftover = _package(
                product, need_in_product_unit, obs.price_kopecks
            )
        except QuantityError as exc:
            log.error("ошибка данных фасовки/конверсии sku=%s: %s", sku, exc)
            continue
        name = ingredient.name if ingredient is not None else sku
        department = ingredient.department if ingredient is not None else "прочее"
        item = QuoteItem(
            ingredient_id=ingredient_id,
            sku=sku,
            name=name,
            department=department,
            unit=product.unit,
            needed_qty=need_in_product_unit,
            purchase_qty=purchase_qty,
            package_count=count,
            sale_kind=product.sale_kind,
            leftover_qty=leftover,
            cost_kopecks=cost,
            observation_id=obs.idempotency_key,
            price_kind=obs.price_kind,
            product_snapshot=product,
        )
        candidates.append((cost, leftover, sku, item))
    if candidates:
        # минимальный полный cost; при равенстве — меньший leftover; затем стабильный SKU
        candidates.sort(key=lambda c: (c[0], c[1], c[2]))
        return candidates[0][3], None
    if had_stale:
        return None, "stale"
    return None, "missing"


def _product_safe(product: StoreProduct, policy: QuotePolicy, excluded_names: set[str]) -> bool:
    if not (policy.allergen_exclusions or policy.excluded_ingredient_ids or policy.diet):
        return True
    if not product.composition_reviewed:
        return False
    if set(product.allergens).intersection(policy.allergen_exclusions):
        return False
    if policy.diet is not None and not diet_matches(product.diet_tags, policy.diet):
        return False
    return not any(
        allergen.casefold() in (product.composition or "").casefold()
        for allergen in (*policy.allergen_exclusions, *excluded_names)
    )


def quote(
    needs: list[IngredientNeed],
    prices: PriceSnapshot,
    policy: QuotePolicy,
    ingredients: dict[int, Ingredient],
    as_of: date | datetime | None = None,
) -> BasketQuote:
    """Расчёт корзины закупки. Чистая функция: без БД, сети и побочных эффектов."""
    as_of_time = prices.as_of
    if isinstance(as_of, datetime):
        if as_of.utcoffset() is None:
            raise ValueError("as_of требует UTC offset")
        as_of_time = min(as_of_time, as_of.astimezone(UTC))
    elif as_of is not None:
        as_of_time = min(as_of_time, datetime.combine(as_of, time.max, UTC))
    loyalty = policy.loyalty_card_enabled and prices.loyalty_card_enabled
    incomplete_exclusions = any(
        ingredient_id not in ingredients for ingredient_id in policy.excluded_ingredient_ids
    )
    excluded_names = {
        name.casefold()
        for ingredient_id in policy.excluded_ingredient_ids
        if ingredient_id in ingredients
        for name in (ingredients[ingredient_id].name, *ingredients[ingredient_id].aliases)
        if name.strip()
    }

    # 1. Агрегация потребностей по ingredient_id
    requirements = build_shopping_list(needs, ingredients, policy.on_hand)
    items: list[QuoteItem] = []
    home_items = requirements.home_items
    not_purchased = requirements.not_purchased
    missing = list(requirements.unresolved)
    stale: list[int] = []
    home_pending = requirements.home_confirmation_pending

    # 2. Непокупные ресурсы
    # 3. Домашние запасы (отметка «весь объём есть»)
    # Эти группы уже выделены независимо от подбора товаров.
    for requirement in requirements.items:
        ingredient_id = requirement.ingredient_id
        needed = requirement.quantity
        ingredient = ingredients[ingredient_id]

        if incomplete_exclusions:
            missing.append(ingredient_id)
            continue
        # 4. Покупка
        item, problem = _best_purchase(
            ingredient_id, needed, ingredient, prices, loyalty, as_of_time, policy, excluded_names
        )
        if item is not None:
            items.append(item)
        elif problem == "stale":
            stale.append(ingredient_id)
        else:
            missing.append(ingredient_id)

    # Один SKU — одна физическая фасовка даже при нескольких алиасах ингредиента.
    by_sku: dict[str, QuoteItem] = {}
    for item in items:
        previous = by_sku.get(item.sku)
        if previous is None:
            by_sku[item.sku] = item
            continue
        product = item.product_snapshot
        assert product is not None
        if product != previous.product_snapshot or item.observation_id != previous.observation_id:
            raise ValueError(f"несовместимые снимки одной фасовки sku={item.sku}")
        quantity = previous.needed_qty + item.needed_qty
        observation = next(o for o in prices.observations if o.idempotency_key == item.observation_id)
        count, purchased, cost, leftover = _package(product, quantity, observation.price_kopecks)
        by_sku[item.sku] = previous.model_copy(update={
            "needed_qty": quantity, "purchase_qty": purchased, "package_count": count,
            "cost_kopecks": cost, "leftover_qty": leftover,
            "name": f"{previous.name}, {item.name}",
        })
    items = list(by_sku.values())
    # 7. Сортировка по отделам, внутри — по имени
    dept_rank = {d: i for i, d in enumerate(DEPARTMENT_ORDER)}
    items.sort(
        key=lambda it: (dept_rank.get(it.department, len(DEPARTMENT_ORDER)), it.name, it.sku)
    )

    # 5. Бюджет
    budget = policy.budget_kopecks
    limit = budget * (100 + policy.budget_overrun_pct) // 100
    known_total = sum((it.cost_kopecks for it in items), 0)
    complete = not missing and not stale
    total: int | None
    overrun: int
    if complete:
        total = known_total
        overrun = max(0, known_total - budget)
        if known_total <= budget:
            budget_status = "within_budget"
        elif known_total <= limit:
            budget_status = "within_allowance"
        else:
            budget_status = "over_limit"
    else:
        total = None
        overrun = 0
        budget_status = "unknown"

    result = BasketQuote(
        items=items,
        home_items=home_items,
        not_purchased=not_purchased,
        known_total_kopecks=known_total,
        total_kopecks=total,
        budget_kopecks=budget,
        limit_kopecks=limit,
        overrun_kopecks=overrun,
        budget_status=budget_status,
        missing=missing,
        stale=stale,
        home_confirmation_pending=home_pending,
        price_snapshot_id=prices.id,
        calculation_version=CALCULATION_VERSION,
    )
    log.info(
        "quote: позиций=%d, дома=%d, непокупных=%d, missing=%d, stale=%d, "
        "total=%s, бюджет=%s",
        len(items),
        len(home_items),
        len(not_purchased),
        len(missing),
        len(stale),
        total,
        budget_status,
    )
    return result
