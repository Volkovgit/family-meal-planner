"""Append-only price refresh without holding database sessions across network calls."""
from __future__ import annotations

import asyncio
import json
from collections.abc import Callable
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from functools import partial
from typing import Literal

import httpx
from sqlalchemy import func, select
from sqlalchemy.orm import Session, sessionmaker

from app.db.models import IngredientMapRow, IngredientRow, JobLogRow, PriceObservationRow
from app.db.session import session_scope
from app.log import get_logger
from app.services.contracts import Ingredient, PriceObservation, StoreContext, StoreProduct
from app.services.interfaces import PriceSource
from app.services.prices.lenta_mcp import LentaMcpClient, LentaMcpError, LentaPriceSource
from app.services.prices.service import DEFAULT_MAX_AGE_DAYS, PricesService

log = get_logger(__name__)
_SOURCE_ERRORS = (httpx.HTTPError, LentaMcpError, ValueError)


@dataclass(frozen=True)
class RefreshReport:
    job_id: int
    store_id: int
    status: Literal["ok", "partial", "error"]
    observations_received: int
    issues: tuple[str, ...]


@dataclass(frozen=True)
class _RefreshData:
    store: StoreContext
    queries: dict[str, str]
    products: dict[str, StoreProduct]


def _start(factory: sessionmaker[Session], store_id: int) -> int:
    with session_scope(factory) as session:
        row = JobLogRow(
            job=f"prices_refresh:{store_id}", status="running",
            started_at=datetime.now(UTC).isoformat(), finished_at=None,
            details_json=json.dumps({"store_id": store_id, "observations_received": 0, "issues": []}),
        )
        session.add(row)
        session.flush()
        return row.id


def _load(factory: sessionmaker[Session], store_id: int) -> _RefreshData:
    with session_scope(factory) as session:
        store = PricesService(session).get_store(store_id)
        queries: dict[str, str] = {}
        mappings = session.execute(
            select(IngredientMapRow.sku, IngredientRow.document_json)
            .join(IngredientRow, IngredientRow.id == IngredientMapRow.ingredient_id)
            .where(IngredientMapRow.store_id == store_id, IngredientMapRow.status == "confirmed")
            .order_by(IngredientMapRow.ingredient_id, IngredientMapRow.sku)
        )
        for sku, document in mappings:
            if sku not in queries:
                queries[sku] = Ingredient.model_validate_json(document).name
        products: dict[str, StoreProduct] = {}
        if queries:
            rows = session.execute(
                select(PriceObservationRow.sku, PriceObservationRow.document_json)
                .where(PriceObservationRow.store_id == store_id, PriceObservationRow.sku.in_(queries))
                .order_by(
                    func.julianday(PriceObservationRow.observed_at).desc(), PriceObservationRow.id.desc(),
                )
            )
            for sku, document in rows:
                if sku not in products:
                    observation = PriceObservation.model_validate_json(document)
                    if observation.product_snapshot is not None:
                        products[sku] = observation.product_snapshot
                        if len(products) == len(queries):
                            break
        return _RefreshData(store, queries, products)


def _append(factory: sessionmaker[Session], observation: PriceObservation) -> None:
    with session_scope(factory) as session:
        PricesService(session).add_observation(observation)


def _finish(
    factory: sessionmaker[Session], job_id: int, store_id: int,
    status: str, observations_received: int, issues: list[str],
) -> None:
    with session_scope(factory) as session:
        row = session.get(JobLogRow, job_id)
        assert row is not None
        row.status = status
        row.finished_at = datetime.now(UTC).isoformat()
        row.details_json = json.dumps({
            "store_id": store_id, "observations_received": observations_received, "issues": issues,
        }, ensure_ascii=False)


async def _database[T](operation: Callable[[], T]) -> T:
    # A worker thread cannot be cancelled. Join it before closing/finalizing the job.
    task = asyncio.create_task(asyncio.to_thread(operation))
    try:
        return await asyncio.shield(task)
    except asyncio.CancelledError:
        await task
        raise


async def refresh_store(
    factory: sessionmaker[Session], store_id: int, source: PriceSource | None = None,
) -> RefreshReport:
    """Refresh each confirmed SKU once; retain successes and surface source failures."""
    job_id: int | None = None
    received = 0
    issues: list[str] = []

    async def collect(data: _RefreshData, active_source: PriceSource) -> None:
        nonlocal received
        oldest_date = datetime.now(UTC).date() - timedelta(days=DEFAULT_MAX_AGE_DAYS)
        for sku, query in data.queries.items():
            try:
                product = data.products.get(sku)
                if product is None:
                    candidates = await active_source.search(data.store, query)
                    product = next((candidate for candidate in candidates if candidate.sku == sku), None)
                if product is None:
                    issues.append(f"SKU={sku}: товар или известная фасовка не найдены (поиск: {query})")
                    continue
                observation = await active_source.observe(data.store, product, loyalty=True)
                if observation.store_id != store_id or observation.sku != sku:
                    raise ValueError(f"SKU={sku}: источник вернул наблюдение другого магазина/SKU")
                if observation.source == "manual":
                    raise ValueError(f"SKU={sku}: автоматическое обновление не принимает ручную цену")
                if observation.observed_at.tzinfo is None or observation.observed_at.utcoffset() is None:
                    raise ValueError(f"SKU={sku}: время наблюдения без часового пояса")
                if observation.observed_at.utcoffset() != timedelta(0):
                    observation = observation.model_copy(update={
                        "observed_at": observation.observed_at.astimezone(UTC),
                    })
            except _SOURCE_ERRORS as exc:
                issues.append(f"SKU={sku}: {type(exc).__name__}: {exc}")
                log.warning("Обновление цены: %s", issues[-1])
                continue
            received += 1
            await _database(partial(_append, factory, observation))
            if not observation.applicability_confirmed:
                issues.append(f"SKU={sku}: применимость цены не подтверждена")
            if not observation.available:
                issues.append(f"SKU={sku}: товар недоступен")
            if observation.observed_at.date() < oldest_date:
                issues.append(f"SKU={sku}: источник вернул устаревшую цену")

    start = asyncio.create_task(asyncio.to_thread(_start, factory, store_id))
    try:
        try:
            job_id = await asyncio.shield(start)
        except asyncio.CancelledError:
            job_id = await start
            raise
        data = await _database(partial(_load, factory, store_id))
        log.info("Обновление цен запущено: store=%s job=%s SKU=%s", store_id, job_id, len(data.queries))
        if data.queries:
            if source is not None:
                await collect(data, source)
            else:
                async with LentaMcpClient() as client:
                    try:
                        await client.initialize()
                        tools = {tool["name"] for tool in await client.list_tools()}
                        required = {"storefront_product_details"}
                        if len(data.products) != len(data.queries):
                            required.add("storefront_products_search")
                        missing = required - tools
                        if missing:
                            raise LentaMcpError("отсутствуют инструменты: " + ", ".join(sorted(missing)))
                    except _SOURCE_ERRORS as exc:
                        issues.append(f"MCP: {type(exc).__name__}: {exc}")
                        log.warning("Обновление цен: %s", issues[-1])
                    else:
                        await collect(data, LentaPriceSource(client))
        else:
            issues.append("Нет подтверждённых товаров")
        status: Literal["ok", "partial", "error"] = "ok"
        if issues:
            status = "partial" if received or not data.queries else "error"
        await _database(partial(_finish, factory, job_id, store_id, status, received, issues))
        log.info("Обновление цен завершено: store=%s job=%s status=%s received=%s issues=%s",
                 store_id, job_id, status, received, len(issues))
        return RefreshReport(job_id, store_id, status, received, tuple(issues))
    except asyncio.CancelledError:
        if job_id is not None:
            await _database(partial(_finish, factory, job_id, store_id, "cancelled", received, issues))
            log.info("Обновление цен отменено: store=%s job=%s received=%s", store_id, job_id, received)
        raise
    except Exception as exc:
        log.exception("Ошибка обновления цен: store=%s job=%s", store_id, job_id)
        if job_id is not None:
            issues.append(f"{type(exc).__name__}: {exc}")
            await _database(partial(_finish, factory, job_id, store_id, "error", received, issues))
        raise
