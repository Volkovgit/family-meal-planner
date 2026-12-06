"""CLI-команды магазина и цен: mp stores ..., mp prices ..."""
from __future__ import annotations

import asyncio
import json
from datetime import date
from decimal import Decimal
from pathlib import Path
from typing import Any

import typer
from sqlalchemy.orm import Session, sessionmaker

from app.commands.common import database_factory, money_kopecks
from app.config import load_settings
from app.db.session import session_scope
from app.log import get_logger
from app.services.contracts import StoreContext, StoreProduct

log = get_logger(__name__)

stores_app = typer.Typer(help="Торговые точки «Ленты».")
prices_app = typer.Typer(help="Цены, сопоставления, снимки.")


def _factory() -> sessionmaker[Session]:
    return database_factory()


def _search_results_path() -> Path:
    return load_settings().path("db_path").parent / "store-search.json"


@stores_app.command("find")
def stores_find(
    address: str | None = typer.Option(None, "--address"),
    lat: str | None = typer.Option(None, "--lat"),
    lon: str | None = typer.Option(None, "--lon"),
) -> None:
    """Поиск ближайших точек через MCP «Ленты» (live)."""
    from app.services.contracts import Coordinates, LocationQuery
    from app.services.prices.lenta_mcp import LentaMcpClient, LentaPriceSource

    if (lat is None) != (lon is None):
        raise typer.BadParameter("--lat и --lon задаются вместе")
    coords = Coordinates(latitude=Decimal(lat), longitude=Decimal(lon)) if lat and lon else None
    query = LocationQuery(address=address, coordinates=coords)

    async def run() -> list[StoreContext]:
        async with LentaMcpClient() as client:
            return await LentaPriceSource(client).resolve_stores(query)

    stores = asyncio.run(run())
    path = _search_results_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps([st.model_dump(mode="json") for st in stores],
                               ensure_ascii=False), encoding="utf-8")
    for st in stores:
        distance = f"{st.distance_km} км" if st.distance_km is not None else "расстояние неизвестно"
        typer.echo(f"[{st.external_store_id}] {st.address} ({distance}, канал {st.channel})")
    typer.echo("Выберите точку явно: mp stores select --id ALIAS_ID")


@stores_app.command("select")
def stores_select(
    external_id: str = typer.Option(..., "--id", help="aliasId из find"),
    channel: str = typer.Option("lo", "--channel"),
) -> None:
    """Сохранить выбранную точку."""
    from app.services.prices.service import PricesService

    path = _search_results_path()
    if not path.exists():
        raise typer.BadParameter("Сначала выполните mp stores find")
    stores = [StoreContext.model_validate(item) for item in json.loads(path.read_text(encoding="utf-8"))]
    matches = [st for st in stores if st.external_store_id == external_id]
    if len(matches) != 1 or channel not in {"lo", "locc"}:
        raise typer.BadParameter("Неизвестный id из результатов find или канал (lo/locc)")
    ctx = matches[0].model_copy(update={"channel": channel})
    with session_scope(_factory()) as s:
        saved = PricesService(s).save_store(ctx)
    typer.echo(f"Магазин сохранён: id={saved.id} ({saved.address})")


@prices_app.command("probe")
def prices_probe(store_id: int | None = typer.Option(None, "--store-id")) -> None:
    """Диагностика MCP: initialize + список инструментов (live)."""
    from app.services.prices.lenta_mcp import LentaMcpClient

    async def run() -> dict[str, Any]:
        async with LentaMcpClient() as client:
            initialized = await client.initialize()
            tools = await client.list_tools()
            record: dict[str, Any] = {"initialize": initialized, "tools": tools}
            if store_id is not None:
                from app.services.prices.service import PricesService

                with session_scope(_factory()) as session:
                    store = PricesService(session).get_store(store_id)
                record["search"] = await client.call_tool("storefront_products_search", {
                    "storeId": int(store.external_store_id), "channel": store.channel, "query": "молоко",
                })
            return record

    record = asyncio.run(run())
    target = load_settings().path("source_checks_dir") / "lenta-live-probe.json"
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text(json.dumps(record, ensure_ascii=False, indent=2), encoding="utf-8")
    for tool in record["tools"]:
        typer.echo(f"{tool['name']}: {tool.get('description', '')[:100]}")
    typer.echo(f"Артефакт: {target}")


@prices_app.command("set")
def prices_set(
    store_id: int = typer.Option(..., "--store-id"),
    sku: str = typer.Option(..., "--sku"),
    price_rub: str = typer.Option(..., "--price-rub"),
    kind: str = typer.Option("manual", "--kind"),
    valid_until: str | None = typer.Option(None, "--valid-until"),
    product_file: Path | None = typer.Option(None, "--product-file", exists=True),
    loyalty: bool = typer.Option(False, "--loyalty", help="Цена применима с картой"),
) -> None:
    """Ручная цена для магазина/SKU."""
    if kind not in {"manual", "loyalty", "regular"}:
        raise typer.BadParameter("--kind: manual, loyalty или regular")

    from app.services.prices.service import PricesService

    kopecks = money_kopecks(price_rub)
    product = (
        StoreProduct.model_validate_json(product_file.read_text(encoding="utf-8"))
        if product_file else None
    )
    until = date.fromisoformat(valid_until) if valid_until else None
    with session_scope(_factory()) as s:
        obs_id = PricesService(s).set_manual_price(
            store_id, sku, kopecks, until, loyalty_applicable=loyalty or kind == "loyalty",
            product_snapshot=product, conditions=f"Ручная проверка: {kind}",
        )
    typer.echo(f"Наблюдение #{obs_id}: {price_rub} ₽")


@prices_app.command("map")
def prices_map(
    ingredient_id: int | None = typer.Option(None, "--ingredient-id"),
    store_id: int | None = typer.Option(None, "--store-id"),
    sku: str | None = typer.Option(None, "--sku"),
    confirm: bool = typer.Option(False, "--confirm"),
    interactive: bool = typer.Option(False, "--interactive"),
) -> None:
    """Сопоставление ингредиент ↔ товар магазина."""
    if interactive:
        if ingredient_id is None:
            ingredient_id = typer.prompt("ID ингредиента", type=int)
        store_id = store_id if store_id is not None else typer.prompt("ID магазина", type=int)
        sku = sku or typer.prompt("SKU проверенного товара")
        confirm = typer.confirm("Состав и фасовка проверены, подтвердить сопоставление?")
    if ingredient_id is None or store_id is None or sku is None:
        raise typer.BadParameter("Нужны --ingredient-id, --store-id, --sku или --interactive")
    from app.services.prices.service import PricesService

    with session_scope(_factory()) as s:
        svc = PricesService(s)
        svc.propose_mapping(ingredient_id, store_id, sku, review_json="{}")
        if confirm:
            svc.confirm_mapping(ingredient_id, store_id, sku)
    typer.echo("Сопоставление сохранено" + (" и подтверждено" if confirm else ""))


@prices_app.command("snapshot")
def prices_snapshot(
    store_id: int = typer.Option(..., "--store-id"),
    shopping_date: str = typer.Option(..., "--shopping-date"),
    loyalty: bool = typer.Option(True, "--loyalty/--no-loyalty"),
) -> None:
    """Собрать PriceSnapshot из подтверждённых сопоставлений."""
    from app.services.prices.service import PricesService

    with session_scope(_factory()) as s:
        snap = PricesService(s).build_snapshot(
            store_id, date.fromisoformat(shopping_date), loyalty
        )
    typer.echo(json.dumps({
        "id": snap.id, "missing": snap.missing, "stale": snap.stale,
        "observations": len(snap.observations),
    }, ensure_ascii=False))


@prices_app.command("report")
def prices_report(store_id: int = typer.Option(..., "--store-id")) -> None:
    """Свежесть цен по сопоставлениям."""
    from app.services.prices.service import PricesService

    with session_scope(_factory()) as s:
        report = PricesService(s).freshness_report(store_id)
    typer.echo(json.dumps(report, ensure_ascii=False, indent=2))


@prices_app.command("update")
def prices_update(store_id: int = typer.Option(..., "--store-id")) -> None:
    """Обновить наблюдения подтверждённых товаров; неоднозначные цены не применять."""
    from app.services.prices.refresh import refresh_store

    report = asyncio.run(refresh_store(_factory(), store_id))
    typer.echo(f"Обновление #{report.job_id}: {report.status}; наблюдений: {report.observations_received}")
    for issue in report.issues:
        typer.secho(issue, fg=typer.colors.YELLOW)
    if report.status == "error":
        raise typer.Exit(code=1)
    if report.status == "partial":
        raise typer.Exit(code=2)


@prices_app.command("record-fixtures")
def record_fixtures(
    store_id: int = typer.Option(..., "--store-id"),
    query: str = typer.Option(..., "--query"),
    out: Path = typer.Option(Path("data/source-checks/lenta-probe.json"), "--out"),
) -> None:
    """Сохранить реальный tools/list и ответ поиска для независимой диагностики."""
    from app.services.prices.lenta_mcp import LentaMcpClient
    from app.services.prices.service import PricesService

    with session_scope(_factory()) as session:
        store = PricesService(session).get_store(store_id)

    async def collect() -> dict[str, Any]:
        async with LentaMcpClient() as client:
            initialized = await client.initialize()
            tools = await client.list_tools()
            search = await client.call_tool("storefront_products_search", {
                "storeId": int(store.external_store_id), "channel": store.channel, "query": query,
            })
        return {"initialize": initialized, "tools": tools, "search": search}

    result = asyncio.run(collect())
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(json.dumps(result, ensure_ascii=False, indent=2), encoding="utf-8")
    typer.echo(str(out))


@prices_app.command("reprice")
def reprice(
    plan_id: int = typer.Option(..., "--plan-id"),
    accept: bool = typer.Option(False, "--accept"),
) -> None:
    """Явно рассчитать стоимость сохранённого меню вне основного сценария."""
    from app.services.prices.planning import CostService

    with session_scope(_factory()) as session:
        service = CostService(session)
        result = service.reprice(plan_id)
        typer.echo(f"Статус: {result.status}")
        for reason in result.reasons:
            typer.echo(reason)
        if accept and result.status == "ready":
            saved = service.save_plan(result)
            typer.echo(f"Принята новая ревизия #{saved}")
        else:
            saved = service.save_draft(result)
            typer.echo(f"Предпросмотр #{saved}; активное меню не изменено")
