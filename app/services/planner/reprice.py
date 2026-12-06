"""Явная переоценка сохранённого меню без нового подбора блюд."""
from __future__ import annotations

import hashlib

from app.config import DEFAULTS
from app.log import get_logger
from app.services.contracts import PlanResult, PriceSnapshot, Provenance
from app.services.planner.service import PlannerService, _as_draft
from app.services.prices.service import PricesService

log = get_logger(__name__)


def reprice(service: PlannerService, plan_id: int, prices: PriceSnapshot | None = None) -> PlanResult:
    """Вернуть новый предпросмотр; сохранение и принятие выполняются отдельно."""
    draft = _as_draft(service.get_document(plan_id))
    metadata = service.get_metadata(plan_id)
    request = draft.request_snapshot
    request_row = service._week_request_row(request.week_key)
    service._check_version(request_row, int(metadata["request_version"]))
    service._check_request(request_row, request)
    active = service._active_row(request_row.id)
    if metadata["state"] not in {"accepted", "draft"} or (
        metadata["state"] == "draft" and active is not None
        and int(metadata["revision"]) <= active.revision
    ):
        raise ValueError("устаревшая ревизия меню для переоценки")
    if request.budget_kopecks is None:
        raise ValueError("для переоценки нужен бюджет")
    if request.store_id is None:
        raise ValueError("не выбрана торговая точка для переоценки")

    price_service = PricesService(service._session)
    store = draft.price_snapshot.store_context if draft.price_snapshot else price_service.get_store(
        request.store_id,
    )
    fresh = prices if prices is not None else price_service.build_snapshot(
        request.store_id, request.shopping_date, request.loyalty_card_enabled,
        max_age_days=int(DEFAULTS["price_max_age_days"]),
    )
    if (
        fresh.store_context.id != request.store_id
        or (fresh.store_context.chain, fresh.store_context.external_store_id, fresh.store_context.channel)
        != (store.chain, store.external_store_id, store.channel)
        or fresh.shopping_date != request.shopping_date
        or fresh.loyalty_card_enabled != request.loyalty_card_enabled
        or any(item.store_id != request.store_id for item in fresh.observations)
        or any(item.store_id != request.store_id for item in fresh.mappings)
    ):
        raise ValueError("снимок цен не соответствует магазину, каналу, дате или карте анкеты")
    # Явный вход тоже принадлежит вызывающему коду: предпросмотр не делит его mutable-поля.
    draft.price_snapshot = fresh.model_copy(deep=True) if prices is not None else fresh
    provenance = draft.provenance or Provenance(
        algorithm_version=str(DEFAULTS["algorithm_version"]), seed=request.seed,
        input_hash=hashlib.sha256(draft.model_dump_json().encode()).hexdigest(),
    )
    draft.provenance = provenance.model_copy(update={
        "mode": "reprice", "budget_search_attempted": False,
        "budget_search_outcome": "not_attempted", "reserve_reason": None,
    })
    from app.services.prices.planning import CostService

    result = CostService(service._session)._evaluate(draft)
    result.diagnostics.update(
        request_version=str(request_row.version), base_active_id=str(active.id if active else 0),
    )
    log.info("меню переоценено: plan=%s status=%s snapshot=%s", plan_id, result.status, fresh.id)
    return result
