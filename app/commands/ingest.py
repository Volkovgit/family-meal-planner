"""CLI-команды парсера: mp sources ..., mp ingest ..."""
from __future__ import annotations

import json
from collections.abc import Callable
from pathlib import Path
from time import sleep
from urllib.robotparser import RobotFileParser

import typer

from app.ingestion.sources.food_ru import FoodRuParser
from app.ingestion.sources.medlineplus import MedlinePlusParser
from app.log import get_logger
from app.services.interfaces import RecipeParser

log = get_logger(__name__)

sources_app = typer.Typer(help="Проверки источников рецептов (live).")
ingest_app = typer.Typer(help="Парсер рецептов: fetch/parse/export.")

PARSERS: dict[str, tuple[Callable[[], RecipeParser], str]] = {
    "food_ru": (FoodRuParser, "https://food.ru/recipes/182995-ovsianaia-kasha-1691871784"),
    "medlineplus": (MedlinePlusParser, "https://medlineplus.gov/recipes/mushroom-bulgur-pilaf/"),
}


def _make_parser(source: str) -> RecipeParser:
    entry = PARSERS.get(source)
    if entry is None:
        raise typer.BadParameter(f"Неизвестный источник: {source}")
    return entry[0]()


@sources_app.command("check")
def sources_check(source: str = typer.Option("food_ru", "--source")) -> None:
    """Живая проба источника: robots + одна карточка (не массовая загрузка)."""
    import httpx

    entry = PARSERS.get(source)
    if entry is None:
        raise typer.BadParameter(f"Неизвестный источник: {source}")
    url = entry[1]
    agent = "family-meal-planner/1.0"
    with httpx.Client(timeout=15, headers={"User-Agent": agent}, follow_redirects=True) as client:
        robots = client.get(f"https://{url.split('/')[2]}/robots.txt")
        typer.echo(f"robots.txt: HTTP {robots.status_code}")
        if robots.status_code != 200 and robots.status_code not in {404, 410}:
            log.warning("Источник %s: robots HTTP %s, карточка не запрашивалась", source, robots.status_code)
            raise typer.Exit(code=1)
        rules = RobotFileParser()
        rules.parse(robots.text.splitlines() if robots.status_code == 200 else [])
        if not rules.can_fetch(agent, url):
            typer.secho("robots.txt запрещает карточку — остановить обход", fg=typer.colors.RED)
            raise typer.Exit(code=1)
        sleep(2)
        page = client.get(url)
    typer.echo(f"карточка: HTTP {page.status_code}, {len(page.content)} байт")
    if page.status_code != 200:
        typer.secho("Источник недоступен — остановить обход", fg=typer.colors.RED)
        raise typer.Exit(code=1)


@ingest_app.command("fetch")
def ingest_fetch(
    source: str = typer.Option(..., "--source"),
    manifest: Path = typer.Option(..., "--manifest", exists=True),
    force: bool = typer.Option(False, "--force"),
) -> None:
    """Скачать карточки по manifest (пауза ≥2 с, resume)."""
    from app.config import load_settings
    from app.ingestion.fetch import SourceBlocked, fetch_urls
    from app.ingestion.manifest import load_manifest

    settings = load_settings()
    entries = load_manifest(manifest)
    try:
        artifacts = fetch_urls(
            entries, source, settings.path("raw_dir"), force=force
        )
    except SourceBlocked as exc:
        typer.secho(f"Источник остановлен: {exc}", fg=typer.colors.RED)
        raise typer.Exit(code=1) from exc
    typer.echo(f"Артефактов: {len(artifacts)}")


@ingest_app.command("parse")
def ingest_parse(
    from_dir: Path = typer.Option(..., "--from", exists=True),
    out: Path = typer.Option(..., "--out"),
    source: str = typer.Option("food_ru", "--source"),
) -> None:
    """Разобрать артефакты в JSONL RawRecipe (офлайн)."""
    from app.ingestion.export import export_jsonl, parse_dir

    parser = _make_parser(source)
    recipes, errors = parse_dir(from_dir, parser)
    export_jsonl(recipes, out)
    typer.echo(f"Разобрано: {len(recipes)}, ошибок: {len(errors)}")
    for err in errors:
        typer.secho(f"  - {err}", fg=typer.colors.YELLOW)


@ingest_app.command("run")
def ingest_run(
    source: str = typer.Option(..., "--source"),
    manifest: Path = typer.Option(..., "--manifest", exists=True),
    target_per_meal: int = typer.Option(20, "--target-per-meal"),
) -> None:
    """fetch + parse + export одной командой (live)."""
    from app.config import load_settings
    from app.ingestion.export import export_jsonl, parse_dir
    from app.ingestion.fetch import SourceBlocked, fetch_urls
    from app.ingestion.manifest import load_manifest

    settings = load_settings()
    entries = load_manifest(manifest)
    try:
        fetch_urls(entries, source, settings.path("raw_dir"))
    except SourceBlocked as exc:
        typer.secho(f"Источник остановлен: {exc}", fg=typer.colors.RED)
        raise typer.Exit(code=1) from exc
    parser = _make_parser(source)
    recipes, errors = parse_dir(settings.path("raw_dir") / source, parser)
    out = settings.path("imports_dir") / f"{source}.jsonl"
    export_jsonl(recipes, out)
    typer.echo(json.dumps({
        "parsed": len(recipes), "errors": len(errors), "out": str(out),
        "target_per_meal": target_per_meal,
        "note": "run не утверждает карточки: проверка и approve — mp recipes",
    }, ensure_ascii=False, indent=2))


@ingest_app.command("report")
def ingest_report(
    source: str = typer.Option("food_ru", "--source"),
) -> None:
    """Сводка: артефакты, импортированные карточки, дефицит."""
    from app.commands.common import database_factory
    from app.config import load_settings
    from app.db.session import session_scope
    from app.services.recipes.service import CatalogService

    settings = load_settings()
    raw_dir = settings.path("raw_dir") / source
    artifacts = len(list(raw_dir.glob("*.html"))) if raw_dir.is_dir() else 0
    factory = database_factory()
    with session_scope(factory) as s:
        stats = CatalogService(s).stats()
    typer.echo(json.dumps({"artifacts": artifacts, "catalog": stats},
                          ensure_ascii=False, indent=2, default=str))
