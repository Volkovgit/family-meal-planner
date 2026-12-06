"""Тесты модуля prices: офлайн, httpx.MockTransport поверх записанных проб MCP.

Ответы MCP — реальные артефакты data/source-checks/artifacts/lenta_*.json;
дополнительные позиции помечены synthetic.
"""
from __future__ import annotations

import hashlib
import json
from datetime import UTC, date, datetime, timedelta
from decimal import Decimal
from pathlib import Path
from typing import Any, Literal

import httpx
import pytest
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.db.models import IngredientRow, PriceObservationRow
from app.services.contracts import (
    Coordinates,
    LocationQuery,
    PriceObservation,
    StoreContext,
    StoreProduct,
)
from app.services.prices import (
    LentaMcpClient,
    LentaMcpError,
    LentaPriceSource,
    PricesService,
    parse_package,
    rub_to_kopecks,
)

ARTIFACTS = Path(__file__).parent.parent / "data" / "source-checks" / "artifacts"


def _artifact(name: str) -> dict[str, Any]:
    data: dict[str, Any] = json.loads((ARTIFACTS / name).read_text(encoding="utf-8"))
    return data


def _rpc_result(inner: Any) -> dict[str, Any]:
    return {
        "jsonrpc": "2.0",
        "id": 1,
        "result": {"content": [{"type": "text", "text": json.dumps(inner, ensure_ascii=False)}]},
    }


def _tool_handler(routes: dict[str, Any], calls: list[str] | None = None) -> Any:
    def handler(request: httpx.Request) -> httpx.Response:
        body = json.loads(request.content)
        assert body["jsonrpc"] == "2.0"
        if body["method"] == "tools/call":
            name = body["params"]["name"]
            if calls is not None:
                calls.append(name)
            response = routes[name]
            if isinstance(response, httpx.Response):
                return response
            return httpx.Response(200, json=response)
        if body["method"] == "initialize":
            return httpx.Response(
                200,
                json={
                    "jsonrpc": "2.0",
                    "id": body["id"],
                    "result": {"serverInfo": {"name": "Lenta MCP Server", "version": "0.0.1"}},
                },
            )
        if body["method"] == "tools/list":
            return httpx.Response(200, json=_artifact("lenta_tools.json"))
        return httpx.Response(200, json={"jsonrpc": "2.0", "id": body["id"], "result": {}})

    return handler


def _source(routes: dict[str, Any], calls: list[str] | None = None) -> LentaPriceSource:
    client = LentaMcpClient(transport=httpx.MockTransport(_tool_handler(routes, calls)))
    return LentaPriceSource(client)


# --------------------------------------------------------------- client


async def test_client_initialize_and_list_tools() -> None:
    source = _source({})
    client = source._client
    info = await client.initialize()
    assert info["serverInfo"]["name"] == "Lenta MCP Server"
    tools = await client.list_tools()
    names = {t["name"] for t in tools}
    assert "storefront_resolve_store" in names
    assert "storefront_product_details" in names


async def test_client_retries_on_5xx() -> None:
    attempts = {"n": 0}

    def handler(request: httpx.Request) -> httpx.Response:
        attempts["n"] += 1
        if attempts["n"] < 3:
            return httpx.Response(503, text="boom")
        return httpx.Response(200, json=_rpc_result({"ok": True, "data": {"hubs": []}}))

    client = LentaMcpClient(transport=httpx.MockTransport(handler))
    result = await client.call_tool("storefront_resolve_store", {"address": "x"})
    assert result["ok"] is True
    assert attempts["n"] == 3


async def test_client_gives_up_after_3_attempts() -> None:
    attempts = {"n": 0}

    def handler(request: httpx.Request) -> httpx.Response:
        attempts["n"] += 1
        return httpx.Response(500, text="boom")

    client = LentaMcpClient(transport=httpx.MockTransport(handler))
    with pytest.raises(LentaMcpError, match="3 попыток"):
        await client.call_tool("storefront_resolve_store", {"address": "x"})
    assert attempts["n"] == 3


async def test_client_no_retry_on_4xx() -> None:
    attempts = {"n": 0}

    def handler(request: httpx.Request) -> httpx.Response:
        attempts["n"] += 1
        return httpx.Response(400, text="bad request")

    client = LentaMcpClient(transport=httpx.MockTransport(handler))
    with pytest.raises(LentaMcpError, match="HTTP 400"):
        await client.call_tool("storefront_resolve_store", {"address": "x"})
    assert attempts["n"] == 1


async def test_client_jsonrpc_error() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(
            200, json={"jsonrpc": "2.0", "id": 1, "error": {"code": -32601, "message": "no method"}}
        )

    client = LentaMcpClient(transport=httpx.MockTransport(handler))
    with pytest.raises(LentaMcpError, match="no method"):
        await client.call_tool("nope", {})


# --------------------------------------------------------------- resolve


async def test_resolve_filters_formats_and_sorts_by_distance() -> None:
    source = _source({"storefront_resolve_store": _artifact("lenta_resolve.json")})
    stores = await source.resolve_stores(LocationQuery(address="Москва, Тверская 1"))
    # alco (7570м) и zoo (16697м) исключены; сортировка по distance, не по порядку ответа
    assert [s.external_store_id for s in stores] == ["1453", "124", "1537", "204622"]
    assert all(s.chain == "lenta" for s in stores)
    assert all(s.channel == "lo" for s in stores)
    assert all(s.resolution_source == "mcp" for s in stores)
    assert stores[0].address == "Москва, Овчинниковская наб., 22/24с1"


async def test_resolve_with_coordinates() -> None:
    seen: dict[str, Any] = {}

    def handler(request: httpx.Request) -> httpx.Response:
        body = json.loads(request.content)
        seen.update(body["params"]["arguments"])
        return httpx.Response(200, json=_artifact("lenta_resolve.json"))

    client = LentaMcpClient(transport=httpx.MockTransport(handler))
    source = LentaPriceSource(client)
    query = LocationQuery(coordinates=Coordinates(latitude=Decimal("55.75"), longitude=Decimal("37.61")))
    stores = await source.resolve_stores(query)
    assert seen == {"latitude": 55.75, "longitude": 37.61}
    assert stores


async def test_resolve_ungeocodable_address_raises_with_text() -> None:
    inner = {"ok": False, "error": "адрес не геокодируется"}
    source = _source({"storefront_resolve_store": _rpc_result(inner)})
    with pytest.raises(LentaMcpError, match="не геокодируется"):
        await source.resolve_stores(LocationQuery(address="ничтожный адрес"))


async def test_resolve_empty_hubs_raises_with_text() -> None:
    inner = {"ok": True, "data": {"hubs": []}}
    source = _source({"storefront_resolve_store": _rpc_result(inner)})
    with pytest.raises(LentaMcpError, match="не найдены"):
        await source.resolve_stores(LocationQuery(address="никуда"))


# --------------------------------------------------------------- search


async def test_search_parses_package_and_skips_unparseable(caplog: pytest.LogCaptureFixture) -> None:
    recorded = _artifact("lenta_search.json")
    inner = json.loads(recorded["result"]["content"][0]["text"])
    # synthetic: товар с непарсящейся фасовкой должен быть пропущен
    inner["data"]["items"].append(
        {"id": 999001, "name": "Синтетический товар без фасовки", "price": 10.0, "package": "по весу"}
    )
    inner["data"]["items"].append(
        {"id": 999002, "name": "Синтетический товар без package", "price": 10.0}
    )
    source = _source({"storefront_products_search": _rpc_result(inner)})
    store = StoreContext(
        id=1,
        chain="lenta",
        external_store_id="1453",
        address="a",
        channel="lo",
        resolution_source="mcp",
        resolved_at=datetime.now(UTC),
    )
    with caplog.at_level("WARNING"):
        products = await source.search(store, "молоко")
    raw_count = len(inner["data"]["items"])
    assert len(products) == raw_count - 2
    assert all(p.sale_kind == "pack" and p.pack_qty is not None for p in products)
    milk = next(p for p in products if p.sku == "445792")
    assert milk.unit == "ml"
    assert milk.pack_qty == Decimal(950)
    assert "999001" in caplog.text and "999002" in caplog.text


@pytest.mark.parametrize(
    ("package", "unit", "qty"),
    [
        ("950мл", "ml", Decimal(950)),
        ("400г", "g", Decimal(400)),
        ("10шт", "pcs", Decimal(10)),
        ("1л", "ml", Decimal(1000)),
        ("1,5кг", "g", Decimal(1500)),
        (" 500 г ", "g", Decimal(500)),
    ],
)
def test_parse_package(package: str, unit: str, qty: Decimal) -> None:
    assert parse_package(package) == (unit, qty)


@pytest.mark.parametrize("package", [None, "", "по весу", "набор", "мл", "0г"])
def test_parse_package_unknown(package: str | None) -> None:
    assert parse_package(package) is None


# --------------------------------------------------------------- observe


def test_rub_to_kopecks_exact() -> None:
    assert rub_to_kopecks(99.99) == 9999
    assert rub_to_kopecks(137.99) == 13799
    assert rub_to_kopecks(0.1) == 10
    assert rub_to_kopecks("76.99") == 7699


async def test_observe_regular_price_not_loyalty() -> None:
    source = _source({"storefront_product_details": _artifact("lenta_details.json")})
    store = StoreContext(
        id=7,
        chain="lenta",
        external_store_id="1453",
        address="a",
        channel="lo",
        resolution_source="mcp",
        resolved_at=datetime.now(UTC),
    )
    product = StoreProduct(sku="445792", name="Молоко", unit="ml", sale_kind="pack", pack_qty=Decimal(950))
    obs = await source.observe(store, product, loyalty=True)
    assert obs.price_kopecks == 9999  # 99.99 → точные копейки
    assert obs.price_kind == "regular"  # MCP не возвращает цену по карте
    assert obs.loyalty_applicable is False
    assert obs.applicability_confirmed is False
    assert obs.source == "mcp"
    assert obs.available is True  # stock=58
    assert obs.conditions is not None and "priceType=promo" in obs.conditions
    assert "discountPercent=28" in obs.conditions
    assert obs.store_id == 7 and obs.sku == "445792"


async def test_observe_out_of_stock_unavailable() -> None:
    inner = {"ok": True, "data": {"item": {"id": 1, "price": 10.0, "stock": 0, "discountPercent": 0}}}
    source = _source({"storefront_product_details": _rpc_result(inner)})
    store = StoreContext(
        id=1, chain="lenta", external_store_id="1", address="a",
        channel="lo", resolution_source="mcp", resolved_at=datetime.now(UTC),
    )
    product = StoreProduct(sku="1", name="x", unit="g", sale_kind="pack", pack_qty=Decimal(100))
    obs = await source.observe(store, product, loyalty=False)
    assert obs.available is False
    assert obs.conditions is None


# --------------------------------------------------------------- service


def _seed_ingredients(session: Session, *ids: int) -> None:
    """ingredient_map ссылается FK на ingredients — нужны строки-заглушки (synthetic)."""
    for i in ids:
        session.add(IngredientRow(id=i, name=f"synthetic-ingredient-{i}", document_json="{}"))
    session.flush()


def _store_ctx() -> StoreContext:
    return StoreContext(
        id=0,
        chain="lenta",
        external_store_id="1453",
        address="Москва, Овчинниковская наб., 22/24с1",
        channel="lo",
        resolution_source="mcp",
        resolved_at=datetime.now(UTC),
    )


def _obs(
    store_id: int,
    sku: str,
    price: int,
    *,
    days_ago: int = 0,
    source: Literal["mcp", "manual"] = "mcp",
    valid_until: date | None = None,
    available: bool = True,
    key: str | None = None,
) -> PriceObservation:
    observed = datetime.now(UTC) - timedelta(days=days_ago)
    if key is None:
        raw = f"{store_id}|{sku}|{price}|{days_ago}|{source}"
        key = hashlib.sha256(raw.encode()).hexdigest()[:32]
    return PriceObservation(
        store_id=store_id,
        sku=sku,
        observed_at=observed,
        valid_until=valid_until,
        source=source,
        price_kopecks=price,
        price_kind="manual" if source == "manual" else "regular",
        loyalty_applicable=source == "manual",
        available=available,
        idempotency_key=key,
        product_snapshot=StoreProduct(
            sku=sku, name="synthetic", unit="g", sale_kind="pack", pack_qty=Decimal(100),
        ),
    )


def test_save_store_upsert(session: Session) -> None:
    svc = PricesService(session)
    saved = svc.save_store(_store_ctx())
    assert saved.id > 0
    again = svc.save_store(_store_ctx().model_copy(update={"address": "новый адрес"}))
    assert again.id == saved.id
    loaded = svc.get_store(saved.id)
    assert loaded.address == "новый адрес"
    assert loaded.external_store_id == "1453"
    with pytest.raises(LookupError):
        svc.get_store(9999)


def test_add_observation_idempotent(session: Session) -> None:
    svc = PricesService(session)
    store = svc.save_store(_store_ctx())
    obs = _obs(store.id, "445792", 9999)
    first = svc.add_observation(obs)
    second = svc.add_observation(obs)
    assert first == second
    rows = session.scalars(
        select(PriceObservationRow).where(PriceObservationRow.sku == "445792")
    ).all()
    assert len(rows) == 1


def test_manual_price_priority_and_expiry(session: Session) -> None:
    svc = PricesService(session)
    store = svc.save_store(_store_ctx())
    shopping = date.today() + timedelta(days=2)
    svc.add_observation(_obs(store.id, "sku-a", 9999))  # свежая автоматическая
    _seed_ingredients(session, 1, 2)
    svc.propose_mapping(1, store.id, "sku-a")
    svc.confirm_mapping(1, store.id, "sku-a")

    # ручная приоритетнее автоматической до valid_until
    svc.set_manual_price(
        store.id, "sku-a", 5000, valid_until=shopping,
        loyalty_applicable=True, conditions="цена по карте",
    )
    snap = svc.build_snapshot(store.id, shopping, loyalty_card_enabled=True)
    assert len(snap.observations) == 1
    chosen = snap.observations[0]
    assert chosen.price_kopecks == 5000
    assert chosen.price_kind == "manual"
    assert chosen.source == "manual"
    assert chosen.loyalty_applicable is True
    assert chosen.product_snapshot is not None
    assert chosen.product_snapshot.sku == "sku-a"
    assert snap.missing == [] and snap.stale == []

    # просроченная ручная → действует свежая автоматическая
    svc.add_observation(_obs(store.id, "sku-b", 8888))
    svc.propose_mapping(2, store.id, "sku-b")
    svc.confirm_mapping(2, store.id, "sku-b")
    svc.set_manual_price(store.id, "sku-b", 4000, valid_until=date.today() - timedelta(days=1))
    snap2 = svc.build_snapshot(store.id, shopping, loyalty_card_enabled=True)
    chosen_b = next(o for o in snap2.observations if o.sku == "sku-b")
    assert chosen_b.price_kopecks == 8888
    assert chosen_b.price_kind == "regular"


def test_snapshot_missing_stale_and_stable_id(session: Session, monkeypatch: pytest.MonkeyPatch) -> None:
    svc = PricesService(session)
    store = svc.save_store(_store_ctx())
    shopping = date.today() + timedelta(days=2)
    svc.add_observation(_obs(store.id, "sku-fresh", 1000))
    svc.add_observation(_obs(store.id, "sku-old", 2000, days_ago=30))  # старше max_age=7
    svc.add_observation(_obs(store.id, "sku-unavail", 3000, available=False))
    _seed_ingredients(session, 1, 2, 3, 4, 5)
    for ingredient_id, sku in [(1, "sku-fresh"), (2, "sku-old"), (3, "sku-unavail"), (4, "sku-none")]:
        svc.propose_mapping(ingredient_id, store.id, sku)
        svc.confirm_mapping(ingredient_id, store.id, sku)
    svc.propose_mapping(5, store.id, "sku-candidate")  # не confirmed — не участвует

    fixed_now = datetime.now(UTC)

    class FixedDatetime(datetime):
        @classmethod
        def now(cls, tz: Any = None) -> Any:
            return fixed_now

    monkeypatch.setattr("app.services.prices.service.datetime", FixedDatetime)

    snap = svc.build_snapshot(store.id, shopping, loyalty_card_enabled=True)
    assert snap.missing == [4]
    assert sorted(snap.stale) == [2, 3]
    assert [o.sku for o in snap.observations] == ["sku-fresh"]
    assert [m.ingredient_id for m in snap.mappings] == [1, 2, 3, 4]
    assert snap.store_context.id == store.id
    assert snap.shopping_date == shopping
    assert len(snap.id) == 16

    # стабильный id: тот же вход → тот же хэш
    snap2 = svc.build_snapshot(store.id, shopping, loyalty_card_enabled=True)
    assert snap2.id == snap.id
    # id — хэш канонического json без id
    payload = snap.model_dump(mode="json")
    payload.pop("id")
    expected = hashlib.sha256(
        json.dumps(payload, sort_keys=True, ensure_ascii=False).encode()
    ).hexdigest()[:16]
    assert snap.id == expected
    # другой shopping_date → другой снимок
    snap3 = svc.build_snapshot(store.id, shopping + timedelta(days=1), loyalty_card_enabled=True)
    assert snap3.id != snap.id


def test_build_snapshot_does_not_mutate_observations(session: Session) -> None:
    svc = PricesService(session)
    store = svc.save_store(_store_ctx())
    svc.add_observation(_obs(store.id, "sku-a", 9999))
    _seed_ingredients(session, 1)
    svc.propose_mapping(1, store.id, "sku-a")
    svc.confirm_mapping(1, store.id, "sku-a")
    before = session.scalars(select(PriceObservationRow)).all()
    before_json = [(r.id, r.document_json, r.price_kopecks) for r in before]
    svc.build_snapshot(store.id, date.today(), loyalty_card_enabled=True)
    after = session.scalars(select(PriceObservationRow)).all()
    after_json = [(r.id, r.document_json, r.price_kopecks) for r in after]
    assert before_json == after_json


def test_mapping_lifecycle(session: Session) -> None:
    svc = PricesService(session)
    store = svc.save_store(_store_ctx())
    _seed_ingredients(session, 1)
    m = svc.propose_mapping(1, store.id, "sku-a", review_json='{"note": "synthetic"}')
    assert m.status == "candidate"
    assert svc.confirmed_mappings(store.id) == []
    svc.confirm_mapping(1, store.id, "sku-a")
    confirmed = svc.confirmed_mappings(store.id)
    assert len(confirmed) == 1 and confirmed[0].sku == "sku-a"
    svc.reject_mapping(1, store.id, "sku-a")
    assert svc.confirmed_mappings(store.id) == []
    with pytest.raises(LookupError):
        svc.confirm_mapping(9, store.id, "нет")


def test_freshness_report(session: Session) -> None:
    svc = PricesService(session)
    store = svc.save_store(_store_ctx())
    svc.add_observation(_obs(store.id, "sku-fresh", 1000))
    svc.add_observation(_obs(store.id, "sku-old", 2000, days_ago=30))
    _seed_ingredients(session, 1, 2, 3)
    for ingredient_id, sku in [(1, "sku-fresh"), (2, "sku-old"), (3, "sku-none")]:
        svc.propose_mapping(ingredient_id, store.id, sku)
        svc.confirm_mapping(ingredient_id, store.id, sku)
    report = svc.freshness_report(store.id)
    assert report == {"fresh": [1], "stale": [2], "missing": [3]}


def test_manual_only_price_requires_and_preserves_package(session: Session) -> None:
    service = PricesService(session)
    store = service.save_store(_store_ctx())
    with pytest.raises(ValueError, match="product_snapshot"):
        service.set_manual_price(store.id, "manual", 1000, valid_until=None)
    product = StoreProduct(
        sku="manual", name="Manual", unit="pcs", sale_kind="pack", pack_qty=Decimal(10),
    )
    service.set_manual_price(store.id, "manual", 1000, valid_until=None, product_snapshot=product)
    assert service._observations(store.id, "manual")[0].product_snapshot == product


async def test_resolve_unknown_distance_keeps_choice_explicit() -> None:
    response = _rpc_result({"ok": True, "data": {"hubs": [
        {"aliasId": "1", "address": "A", "format": "super"},
        {"aliasId": "2", "address": "B", "format": "hyper"},
    ]}})
    source = _source({"storefront_resolve_store": response})
    stores = await source.resolve_stores(LocationQuery(address="test"))
    assert {s.external_store_id for s in stores} == {"1", "2"}
    assert all(s.distance_km is None for s in stores)


def test_effective_observation_obeys_timestamp_expiry_and_applicability() -> None:
    now = datetime(2026, 12, 1, 12, tzinfo=UTC)
    current = _obs(1, "a", 1000).model_copy(update={"observed_at": now})
    for update in (
        {"observed_at": now + timedelta(seconds=1), "source": "manual"},
        {"valid_until": date(2026, 12, 3)},
        {"applicability_confirmed": False},
    ):
        invalid = current.model_copy(update={**update, "price_kopecks": 1})
        chosen = PricesService._select_effective([current, invalid], date(2026, 12, 5), 7, now)
        assert chosen == current


async def test_same_price_new_collection_retains_changed_availability(session: Session) -> None:
    inner = {"ok": True, "data": {"item": {
        "id": 1, "price": 10, "priceType": "regular", "stock": 1,
    }}}
    source = _source({"storefront_product_details": _rpc_result(inner)})
    service = PricesService(session)
    store = service.save_store(_store_ctx())
    product = StoreProduct(sku="1", name="x", unit="g", sale_kind="pack", pack_qty=Decimal(100))
    available = await source.observe(store, product, loyalty=False)
    inner["data"]["item"]["stock"] = 0
    source = _source({"storefront_product_details": _rpc_result(inner)})
    unavailable = await source.observe(store, product, loyalty=False)
    service.add_observation(available)
    service.add_observation(unavailable)
    observations = service._observations(store.id, "1")
    assert {observation.available for observation in observations} == {True, False}


def test_effective_price_does_not_resurrect_out_of_stock_sku() -> None:
    now = datetime(2026, 12, 1, 12, tzinfo=UTC)
    previous = _obs(1, "a", 1000).model_copy(update={"observed_at": now - timedelta(hours=1)})
    unavailable = previous.model_copy(update={"observed_at": now, "available": False})
    assert PricesService._select_effective([previous, unavailable], now.date(), 7, now) is None
