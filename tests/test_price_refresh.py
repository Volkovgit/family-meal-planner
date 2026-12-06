"""Offline refresh tests: append-only prices, bounded sessions and durable job states."""
from __future__ import annotations

import asyncio
import json
import threading
from collections.abc import Callable
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from typing import Any

import httpx
import pytest
from sqlalchemy import select
from sqlalchemy.orm import Session, sessionmaker

from app.db.models import (
    IngredientRow,
    JobLogRow,
    PlanRow,
    PriceObservationRow,
    WeekRequestRow,
)
from app.db.session import session_scope
from app.services.contracts import (
    Ingredient,
    LocationQuery,
    PriceObservation,
    StoreContext,
    StoreProduct,
)
from app.services.prices import refresh as backend
from app.services.prices.lenta_mcp import LentaMcpClient, LentaMcpError
from app.services.prices.refresh import refresh_store
from app.services.prices.service import PricesService
from tests.factories import make_plan, make_store


def _product(sku: str, pack_qty: int = 900) -> StoreProduct:
    return StoreProduct(
        sku=sku, name=f"Товар {sku}", unit="g", sale_kind="pack", pack_qty=Decimal(pack_qty),
    )


def _observation(
    product: StoreProduct, key: str, *, observed_at: datetime | None = None,
    available: bool = True, confirmed: bool = True, price: int = 12345,
) -> PriceObservation:
    return PriceObservation(
        store_id=1, sku=product.sku, product_snapshot=product,
        observed_at=observed_at or datetime.now(UTC), source="mcp",
        price_kopecks=price, price_kind="regular", loyalty_applicable=False,
        available=available, applicability_confirmed=confirmed, idempotency_key=key,
    )


def _seed(factory: sessionmaker[Session], skus: tuple[str, ...] = ("100",)) -> None:
    with session_scope(factory) as session:
        service = PricesService(session)
        service.save_store(make_store())
        for index, sku in enumerate(skus, start=1):
            ingredient = Ingredient(id=index, name=f"Ингредиент {index}", unit="g", department="бакалея")
            session.add(IngredientRow(
                id=index, name=ingredient.name, document_json=ingredient.model_dump_json(),
            ))
            session.flush()
            service.propose_mapping(index, 1, sku)
            service.confirm_mapping(index, 1, sku)
            service.add_observation(_observation(
                _product(sku), f"old-{index}", observed_at=datetime.now(UTC) - timedelta(days=1), price=9999,
            ))


def _observations(factory: sessionmaker[Session]) -> list[PriceObservation]:
    with session_scope(factory) as session:
        return [PriceObservation.model_validate_json(row.document_json) for row in session.scalars(
            select(PriceObservationRow).order_by(PriceObservationRow.id),
        )]


def _job(factory: sessionmaker[Session]) -> JobLogRow:
    with session_scope(factory) as session:
        row = session.scalar(select(JobLogRow).order_by(JobLogRow.id.desc()))
        assert row is not None
        return row


class Source:
    def __init__(self) -> None:
        self.observed: list[StoreProduct] = []
        self.searched: list[str] = []
        self.candidates: list[StoreProduct] = []
        self.failures: dict[str, Exception] = {}
        self.results: dict[str, PriceObservation] = {}
        self.before_observe: Callable[[], None] = lambda: None

    async def resolve_stores(self, location: LocationQuery) -> list[StoreContext]:
        raise AssertionError("Store resolution is not part of refresh")

    async def search(self, store: StoreContext, query: str) -> list[StoreProduct]:
        assert store.id == 1
        self.searched.append(query)
        return self.candidates

    async def observe(self, store: StoreContext, product: StoreProduct, loyalty: bool) -> PriceObservation:
        assert store.id == 1 and loyalty
        self.before_observe()
        self.observed.append(product)
        if product.sku in self.failures:
            raise self.failures[product.sku]
        return self.results.get(product.sku) or _observation(product, f"new-{product.sku}")


async def test_refresh_appends_latest_product_and_preserves_manual_priority(
    session_factory: sessionmaker[Session],
) -> None:
    _seed(session_factory)
    with session_scope(session_factory) as session:
        service = PricesService(session)
        service.add_observation(_observation(_product("100", 450), "latest-product"))
        service.set_manual_price(1, "100", 7777, datetime.now(UTC).date() + timedelta(days=30))
        before = list(session.scalars(
            select(PriceObservationRow.document_json).order_by(PriceObservationRow.id),
        ))
    source = Source()
    report = await refresh_store(session_factory, 1, source)
    assert (report.status, report.observations_received, report.issues) == ("ok", 1, ())
    assert source.observed == [_product("100", 450)]
    assert not source.searched
    with session_scope(session_factory) as session:
        after = list(session.scalars(
            select(PriceObservationRow.document_json).order_by(PriceObservationRow.id),
        ))
        assert after[:-1] == before
        snapshot = PricesService(session).build_snapshot(1, datetime.now(UTC).date(), True)
        assert snapshot.observations[0].price_kopecks == 7777
        assert snapshot.observations[0].source == "manual"
    job = _job(session_factory)
    assert job.id == report.job_id and job.job == "prices_refresh:1" and job.status == "ok"
    assert datetime.fromisoformat(job.started_at).utcoffset() == timedelta(0)
    assert job.finished_at is not None
    assert datetime.fromisoformat(job.finished_at).utcoffset() == timedelta(0)
    assert json.loads(job.details_json) == {
        "store_id": 1, "observations_received": 1, "issues": [],
    }


async def test_refresh_fetches_unique_confirmed_skus_only(
    session_factory: sessionmaker[Session],
) -> None:
    _seed(session_factory, ("100", "100", "200", "300", "400"))
    with session_scope(session_factory) as session:
        service = PricesService(session)
        service._set_mapping_status(3, 1, "200", "candidate")
        service.reject_mapping(4, 1, "300")
        service.reject_mapping(5, 1, "400")
        other = service.save_store(make_store().model_copy(update={"external_store_id": "other"}))
        service.propose_mapping(5, other.id, "400")
        service.confirm_mapping(5, other.id, "400")
    source = Source()
    report = await refresh_store(session_factory, 1, source)
    assert report.observations_received == 1
    assert [product.sku for product in source.observed] == ["100"]
    assert not source.searched
    updated = [obs.sku for obs in _observations(session_factory) if obs.idempotency_key.startswith("new-")]
    assert updated == ["100"]


async def test_missing_snapshot_searches_canonical_name_and_uses_exact_sku(
    session_factory: sessionmaker[Session],
) -> None:
    _seed(session_factory)
    with session_scope(session_factory) as session:
        row = session.scalar(select(PriceObservationRow))
        assert row is not None
        observation = PriceObservation.model_validate_json(row.document_json)
        row.document_json = observation.model_copy(update={"product_snapshot": None}).model_dump_json()
    source = Source()
    source.candidates = [_product("999"), _product("100", 500)]
    report = await refresh_store(session_factory, 1, source)
    assert report.status == "ok"
    assert source.searched == ["Ингредиент 1"]
    assert source.observed == [_product("100", 500)]
    assert _observations(session_factory)[-1].product_snapshot == _product("100", 500)


@pytest.mark.parametrize("candidates", [[], [_product("999")]])
async def test_missing_product_or_pack_reports_partial_without_guessing(
    session_factory: sessionmaker[Session], candidates: list[StoreProduct],
) -> None:
    _seed(session_factory, ("100", "200"))
    with session_scope(session_factory) as session:
        row = session.scalar(select(PriceObservationRow).where(PriceObservationRow.sku == "200"))
        assert row is not None
        old = PriceObservation.model_validate_json(row.document_json)
        row.document_json = old.model_copy(update={"product_snapshot": None}).model_dump_json()
    source = Source()
    source.candidates = candidates
    report = await refresh_store(session_factory, 1, source)
    assert report.status == "partial" and report.observations_received == 1
    assert "SKU=200" in report.issues[0] and "фасовка" in report.issues[0]
    assert [product.sku for product in source.observed] == ["100"]
    assert _job(session_factory).status == "partial"


@pytest.mark.parametrize("failure", [
    httpx.ConnectError("offline"), LentaMcpError("нет цены в ответе"), ValueError("bad price"),
])
async def test_expected_sku_failure_preserves_other_updates(
    session_factory: sessionmaker[Session], failure: Exception,
) -> None:
    _seed(session_factory, ("100", "200"))
    source = Source()
    source.failures["100"] = failure
    report = await refresh_store(session_factory, 1, source)
    assert report.status == "partial" and report.observations_received == 1
    assert str(failure) in report.issues[0] and "SKU=100" in report.issues[0]
    assert [product.sku for product in source.observed] == ["100", "200"]
    assert _observations(session_factory)[-1].sku == "200"
    assert json.loads(_job(session_factory).details_json)["issues"] == list(report.issues)


@pytest.mark.parametrize("flag", ["unconfirmed", "unavailable", "stale"])
async def test_refresh_preserves_nonapplicable_flags(
    session_factory: sessionmaker[Session], flag: str,
) -> None:
    _seed(session_factory)
    source = Source()
    old = datetime.now(UTC) - timedelta(days=30)
    source.results["100"] = _observation(
        _product("100"), "flagged", observed_at=old if flag == "stale" else None,
        available=flag != "unavailable", confirmed=flag != "unconfirmed",
    )
    report = await refresh_store(session_factory, 1, source)
    assert report.status == "partial" and report.observations_received == 1
    assert _observations(session_factory)[-1] == source.results["100"]
    assert report.issues


async def test_all_sku_failures_finish_error_job(session_factory: sessionmaker[Session]) -> None:
    _seed(session_factory)
    source = Source()
    source.failures["100"] = LentaMcpError("нет цены в ответе")
    report = await refresh_store(session_factory, 1, source)
    assert report.status == "error" and report.observations_received == 0
    assert "нет цены" in report.issues[0]
    assert _job(session_factory).status == "error"
    assert [obs.idempotency_key for obs in _observations(session_factory)] == ["old-1"]


async def test_fatal_exception_is_logged_rethrown_and_finishes_job(
    session_factory: sessionmaker[Session], caplog: pytest.LogCaptureFixture,
) -> None:
    _seed(session_factory, ("100", "200"))
    source = Source()
    source.failures["200"] = RuntimeError("programming bug")
    with pytest.raises(RuntimeError, match="programming bug"):
        await refresh_store(session_factory, 1, source)
    job = _job(session_factory)
    assert job.status == "error" and job.finished_at is not None
    assert json.loads(job.details_json)["observations_received"] == 1
    assert "programming bug" in json.loads(job.details_json)["issues"][-1]
    assert _observations(session_factory)[-1].sku == "100"
    assert any(
        record.exc_info is not None for record in caplog.records if "Ошибка обновления" in record.message
    )


async def test_cancel_finishes_job_and_keeps_already_saved_prices(
    session_factory: sessionmaker[Session],
) -> None:
    _seed(session_factory, ("100", "200"))
    entered = asyncio.Event()
    closed = asyncio.Event()

    class BlockingSource(Source):
        async def observe(
            self, store: StoreContext, product: StoreProduct, loyalty: bool,
        ) -> PriceObservation:
            if product.sku == "200":
                entered.set()
                try:
                    await asyncio.Event().wait()
                finally:
                    closed.set()
            return await super().observe(store, product, loyalty)

    task = asyncio.create_task(refresh_store(session_factory, 1, BlockingSource()))
    await asyncio.wait_for(entered.wait(), 2)
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task
    assert closed.is_set()
    job = _job(session_factory)
    assert job.status == "cancelled" and job.finished_at is not None
    assert json.loads(job.details_json)["observations_received"] == 1
    assert _observations(session_factory)[-1].sku == "100"


async def test_network_runs_without_database_transaction_or_event_loop_blocking(
    session_factory: sessionmaker[Session], monkeypatch: pytest.MonkeyPatch,
) -> None:
    _seed(session_factory)
    loop_thread = threading.get_ident()
    original_load = backend._load

    def load(factory: sessionmaker[Session], store_id: int) -> backend._RefreshData:
        assert threading.get_ident() != loop_thread
        return original_load(factory, store_id)

    monkeypatch.setattr(backend, "_load", load)
    source = Source()

    def network_callback() -> None:
        bind = session_factory.kw["bind"]
        assert bind.pool.checkedout() == 0
        with session_scope(session_factory) as session:
            row = session.scalar(select(JobLogRow))
            assert row is not None and row.status == "running"
            row.details_json = '{"network_wrote": true}'
            session.flush()

    source.before_observe = network_callback
    report = await refresh_store(session_factory, 1, source)
    assert report.status == "ok"


async def test_refresh_does_not_change_accepted_plan_or_request(
    session_factory: sessionmaker[Session],
) -> None:
    _seed(session_factory)
    plan = make_plan()
    plan_json = plan.model_dump_json()
    request_json = plan.request_snapshot.model_dump_json()
    with session_scope(session_factory) as session:
        session.add(WeekRequestRow(
            id=1, week_key=plan.week_key, version=1, document_json=request_json,
            updated_at=datetime.now(UTC).isoformat(),
        ))
        session.flush()
        session.add(PlanRow(
            id=1, week_request_id=1, request_version=1, revision=1,
            state="accepted", is_active=1, snapshot_json=plan_json, created_at=plan.created_at.isoformat(),
        ))
    await refresh_store(session_factory, 1, Source())
    with session_scope(session_factory) as session:
        saved_plan = session.get(PlanRow, 1)
        saved_request = session.get(WeekRequestRow, 1)
        assert saved_plan is not None and saved_request is not None
        assert saved_plan.snapshot_json == plan_json
        assert (saved_plan.state, saved_plan.is_active, saved_plan.revision) == ("accepted", 1, 1)
        assert saved_request.document_json == request_json and saved_request.version == 1


@pytest.mark.parametrize("tools,has_snapshot,expected", [
    (["storefront_product_details"], True, "ok"),
    ([], True, "error"),
    (["storefront_product_details"], False, "error"),
    (["storefront_product_details", "storefront_products_search"], False, "ok"),
])
async def test_real_source_initializes_checks_actual_tools_and_closes_client(
    session_factory: sessionmaker[Session], monkeypatch: pytest.MonkeyPatch,
    tools: list[str], has_snapshot: bool, expected: str,
) -> None:
    _seed(session_factory)
    if not has_snapshot:
        with session_scope(session_factory) as session:
            row = session.scalar(select(PriceObservationRow))
            assert row is not None
            old = PriceObservation.model_validate_json(row.document_json)
            row.document_json = old.model_copy(update={"product_snapshot": None}).model_dump_json()
    calls: list[str] = []

    def handler(request: httpx.Request) -> httpx.Response:
        payload = json.loads(request.content)
        method = payload["method"]
        calls.append(method)
        result: dict[str, Any]
        if method == "initialize":
            result = {"serverInfo": {"name": "offline Lenta"}}
        elif method == "tools/list":
            result = {"tools": [{"name": tool} for tool in tools]}
        else:
            tool = payload["params"]["name"]
            assert tool in tools
            calls.append(tool)
            if tool == "storefront_products_search":
                inner = {"data": {"items": [{"id": 100, "name": "Товар", "package": "900г"}]}}
            else:
                inner = {"data": {"item": {"id": 100, "price": "123.45", "priceType": "regular", "stock": 1}}}
            result = {"content": [{"type": "text", "text": json.dumps(inner)}]}
        return httpx.Response(200, json={"jsonrpc": "2.0", "id": payload["id"], "result": result})

    client = LentaMcpClient(transport=httpx.MockTransport(handler))
    monkeypatch.setattr(backend, "LentaMcpClient", lambda: client)
    report = await refresh_store(session_factory, 1)
    assert report.status == expected
    assert calls[:2] == ["initialize", "tools/list"]
    assert client._client.is_closed
    if expected == "error":
        assert calls == ["initialize", "tools/list"]
        assert "отсутствуют инструменты" in report.issues[0]
    else:
        assert _observations(session_factory)[-1].price_kopecks == 12345


@pytest.mark.parametrize("operation", ["_start", "_append"])
async def test_cancellation_joins_database_worker_before_finishing_job(
    session_factory: sessionmaker[Session], monkeypatch: pytest.MonkeyPatch, operation: str,
) -> None:
    _seed(session_factory)
    entered = asyncio.Event()
    release = threading.Event()
    loop = asyncio.get_running_loop()
    original = getattr(backend, operation)

    def blocked(*args: object) -> object:
        result = original(*args)
        loop.call_soon_threadsafe(entered.set)
        assert release.wait(2)
        return result

    monkeypatch.setattr(backend, operation, blocked)
    task = asyncio.create_task(refresh_store(session_factory, 1, Source()))
    try:
        await asyncio.wait_for(entered.wait(), 2)
        task.cancel()
    finally:
        release.set()
    with pytest.raises(asyncio.CancelledError):
        await task
    job = _job(session_factory)
    assert job.status == "cancelled" and job.finished_at is not None
    assert json.loads(job.details_json)["observations_received"] == (operation == "_append")
    saved = [obs for obs in _observations(session_factory) if obs.idempotency_key == "new-100"]
    assert bool(saved) == (operation == "_append")


async def test_no_confirmed_products_finishes_partial_without_opening_mcp(
    session_factory: sessionmaker[Session], monkeypatch: pytest.MonkeyPatch,
) -> None:
    _seed(session_factory)
    with session_scope(session_factory) as session:
        PricesService(session).reject_mapping(1, 1, "100")

    def forbidden_client() -> LentaMcpClient:
        pytest.fail("No confirmed products must not open a network client")

    monkeypatch.setattr(backend, "LentaMcpClient", forbidden_client)
    report = await refresh_store(session_factory, 1)
    assert report.status == "partial" and report.observations_received == 0
    assert report.issues == ("Нет подтверждённых товаров",)
    job = _job(session_factory)
    assert job.status == "partial" and job.finished_at is not None
    assert json.loads(job.details_json)["issues"] == ["Нет подтверждённых товаров"]
    assert [obs.idempotency_key for obs in _observations(session_factory)] == ["old-1"]
