"""Адаптер MCP «Ленты»: JSON-RPC 2.0 клиент и PriceSource.

Поля и возможности API зафиксированы пробой data/source-checks/lenta_mcp.md.
Отдельная цена по карте не подтверждена; promo/неизвестный тип цены требует
ручного уточнения применимости и не используется как подтверждённая regular.
"""
from __future__ import annotations

import asyncio
import hashlib
import itertools
import json
import re
from datetime import UTC, datetime
from decimal import Decimal
from typing import Any

import httpx

from app.log import get_logger
from app.services.contracts import (
    LocationQuery,
    PriceObservation,
    StoreContext,
    StoreProduct,
)
from app.services.interfaces import PriceSource

log = get_logger(__name__)

DEFAULT_ENDPOINT = "https://mcp.lenta.com/mcp"
PROTOCOL_VERSION = "2025-03-26"

# форматы, пригодные для общего меню; alco/zoo исключаются (05 §1)
FOOD_FORMATS = frozenset({"hyper", "super", "mm", "dy"})

_PACKAGE_RE = re.compile(
    r"^\s*(\d+(?:[.,]\d+)?)\s*(мл|л|г|кг|шт)\.?\s*$", re.IGNORECASE
)
_UNIT_MAP = {"мл": "ml", "л": "ml", "г": "g", "кг": "g", "шт": "pcs"}
_FACTOR = {"л": Decimal(1000), "кг": Decimal(1000)}


class LentaMcpError(Exception):
    """Ошибка протокола/транспорта MCP «Ленты»."""


def parse_package(package: str | None) -> tuple[str, Decimal] | None:
    """«950мл»/«400г»/«10шт» → (unit, pack_qty); не парсится → None."""
    if not package:
        return None
    m = _PACKAGE_RE.match(package)
    if not m:
        return None
    qty = Decimal(m.group(1).replace(",", "."))
    suffix = m.group(2).lower()
    qty *= _FACTOR.get(suffix, Decimal(1))
    if qty <= 0:
        return None
    return _UNIT_MAP[suffix], qty


def rub_to_kopecks(price: Any) -> int:
    """Цена в рублях (число) → целые копейки без float-ошибок."""
    return int((Decimal(str(price)) * 100).quantize(Decimal("1")))


class LentaMcpClient:
    """Async JSON-RPC 2.0 клиент к streamable HTTP endpoint «Ленты»."""

    def __init__(
        self,
        endpoint: str = DEFAULT_ENDPOINT,
        timeout: float = 15.0,
        max_attempts: int = 3,
        transport: httpx.AsyncBaseTransport | None = None,
    ) -> None:
        self._endpoint = endpoint
        self._max_attempts = max_attempts
        self._ids = itertools.count(1)
        self._client = httpx.AsyncClient(
            timeout=timeout,
            transport=transport,
            headers={"Accept": "application/json, text/event-stream"},
        )

    async def aclose(self) -> None:
        await self._client.aclose()

    async def __aenter__(self) -> LentaMcpClient:
        return self

    async def __aexit__(self, *exc: object) -> None:
        await self.aclose()

    async def _rpc(self, method: str, params: dict[str, Any] | None = None) -> Any:
        payload: dict[str, Any] = {
            "jsonrpc": "2.0",
            "id": next(self._ids),
            "method": method,
        }
        if params is not None:
            payload["params"] = params
        body = await self._post(payload)
        if "error" in body and body["error"] is not None:
            err = body["error"]
            raise LentaMcpError(f"JSON-RPC ошибка {err.get('code')}: {err.get('message')}")
        return body.get("result")

    async def _post(self, payload: dict[str, Any]) -> dict[str, Any]:
        last_error: Exception | None = None
        for attempt in range(1, self._max_attempts + 1):
            try:
                resp = await self._client.post(self._endpoint, json=payload)
            except httpx.TransportError as exc:
                last_error = exc
                log.warning("MCP сетевая ошибка (попытка %s): %s", attempt, exc)
            else:
                if resp.status_code >= 500:
                    last_error = LentaMcpError(f"HTTP {resp.status_code}")
                    log.warning("MCP HTTP %s (попытка %s)", resp.status_code, attempt)
                elif resp.status_code >= 400:
                    # 4xx не повторяем
                    raise LentaMcpError(f"HTTP {resp.status_code}: {resp.text[:200]}")
                else:
                    try:
                        data: dict[str, Any] = resp.json()
                    except json.JSONDecodeError as exc:
                        raise LentaMcpError("невалидный JSON в ответе MCP") from exc
                    return data
            if attempt < self._max_attempts:
                await asyncio.sleep(0.5 * attempt)
        raise LentaMcpError(f"MCP недоступен после {self._max_attempts} попыток: {last_error}")

    async def initialize(self) -> dict[str, Any]:
        result = await self._rpc(
            "initialize",
            {
                "protocolVersion": PROTOCOL_VERSION,
                "capabilities": {},
                "clientInfo": {"name": "family-meal-planner", "version": "1.0"},
            },
        )
        log.info("MCP initialize: %s", (result or {}).get("serverInfo"))
        return dict(result or {})

    async def list_tools(self) -> list[dict[str, Any]]:
        result = await self._rpc("tools/list")
        tools = (result or {}).get("tools", [])
        return list(tools)

    async def call_tool(self, name: str, arguments: dict[str, Any]) -> Any:
        """Вызов инструмента → распарсенный inner JSON (content[0].text)."""
        result = await self._rpc("tools/call", {"name": name, "arguments": arguments})
        content = (result or {}).get("content") or []
        if not content or content[0].get("type") != "text":
            raise LentaMcpError(f"неожиданный ответ инструмента {name}")
        try:
            return json.loads(content[0]["text"])
        except json.JSONDecodeError as exc:
            raise LentaMcpError(f"инструмент {name} вернул невалидный JSON") from exc


class LentaPriceSource(PriceSource):
    """PriceSource поверх MCP «Ленты»."""

    def __init__(self, client: LentaMcpClient | None = None) -> None:
        self._client = client or LentaMcpClient()

    @staticmethod
    def _store_args(store: StoreContext) -> dict[str, Any]:
        try:
            store_id: int | str = int(store.external_store_id)
        except ValueError:
            store_id = store.external_store_id
        return {"storeId": store_id, "channel": store.channel}

    async def resolve_stores(self, location: LocationQuery) -> list[StoreContext]:
        args: dict[str, Any] = {}
        if location.address:
            args["address"] = location.address
        if location.coordinates is not None:
            args["latitude"] = float(location.coordinates.latitude)
            args["longitude"] = float(location.coordinates.longitude)
        inner = await self._client.call_tool("storefront_resolve_store", args)
        if not inner.get("ok", True):
            raise LentaMcpError(f"адрес не разрешён: {inner.get('error') or inner}")
        data = inner.get("data") or {}
        hubs = data.get("hubs") or []
        if not hubs:
            where = location.address or f"{args.get('latitude')},{args.get('longitude')}"
            raise LentaMcpError(f"по адресу «{where}» магазины не найдены")
        suitable = [h for h in hubs if h.get("format") in FOOD_FORMATS]
        # порядок ответа — НЕ расстояние; сортируем по явному distance
        suitable.sort(key=lambda h: (h.get("distance") is None, h.get("distance") or 0))
        now = datetime.now(UTC)
        stores = [
            StoreContext(
                id=0,  # не сохранён; id выдаёт PricesService.save_store
                chain="lenta",
                external_store_id=str(h["aliasId"]),
                address=str(h.get("address") or ""),
                distance_km=(
                    Decimal(str(h["distance"])) / 1000 if h.get("distance") is not None else None
                ),
                channel="lo",
                resolution_source="mcp",
                resolved_at=now,
            )
            for h in suitable
        ]
        log.info(
            "resolve: %s хабов, подходящих %s (исключены alco/zoo)",
            len(hubs),
            len(stores),
        )
        return stores

    async def search(self, store: StoreContext, query: str) -> list[StoreProduct]:
        inner = await self._client.call_tool(
            "storefront_products_search",
            {"query": query, **self._store_args(store)},
        )
        items = (inner.get("data") or {}).get("items") or []
        products: list[StoreProduct] = []
        for item in items:
            parsed = parse_package(item.get("package"))
            if parsed is None:
                # неизвестная фасовка не угадывается
                log.warning(
                    "товар %s пропущен: не парсится фасовка %r",
                    item.get("id"),
                    item.get("package"),
                )
                continue
            unit, pack_qty = parsed
            products.append(
                StoreProduct(
                    sku=str(item["id"]),
                    name=str(item.get("name") or ""),
                    unit=unit,
                    sale_kind="pack",
                    pack_qty=pack_qty,
                    attributes={
                        k: str(item[k])
                        for k in ("slug", "url", "package")
                        if item.get(k)
                    },
                )
            )
        log.info("поиск «%s»: %s товаров, принято %s", query, len(items), len(products))
        return products

    async def observe(
        self, store: StoreContext, product: StoreProduct, loyalty: bool
    ) -> PriceObservation:
        inner = await self._client.call_tool(
            "storefront_product_details",
            {"id": int(product.sku), **self._store_args(store)},
        )
        item = (inner.get("data") or {}).get("item") or {}
        if item.get("price") is None:
            raise LentaMcpError(f"товар {product.sku}: нет цены в ответе")
        price_kopecks = rub_to_kopecks(item["price"])
        applicability_confirmed = (
            str(item.get("priceType") or "").lower() == "regular"
            and not item.get("discountPercent")
        )
        now = datetime.now(UTC)
        conditions_parts = []
        if item.get("priceType"):
            conditions_parts.append(f"priceType={item['priceType']}")
        if item.get("discountPercent"):
            conditions_parts.append(f"discountPercent={item['discountPercent']}")
        conditions = "; ".join(conditions_parts) or None
        key_src = f"{store.id}|{product.sku}|{now.isoformat()}|{json.dumps(item, sort_keys=True)}"
        # Отсутствие отдельной цены по карте не подтверждает условия акции.
        return PriceObservation(
            store_id=store.id,
            sku=product.sku,
            observed_at=now,
            source="mcp",
            price_kopecks=price_kopecks,
            price_kind="regular",
            loyalty_applicable=False,
            conditions=conditions,
            applicability_confirmed=applicability_confirmed,
            available=int(item.get("stock") or 0) > 0,
            product_snapshot=product,
            idempotency_key=hashlib.sha256(key_src.encode()).hexdigest()[:32],
        )
