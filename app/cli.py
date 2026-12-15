"""CLI `mp`: единая точка входа всех команд приложения."""
from __future__ import annotations

import json
import sys
from pathlib import Path

import typer
from sqlalchemy.orm import Session, sessionmaker

from app.config import ensure_dirs, load_settings, setup_native_libs
from app.log import get_logger, setup_logging

log = get_logger(__name__)

app = typer.Typer(
    name="mp",
    help="Семейный планировщик питания: опрос → меню → закупка → PDF.",
    no_args_is_help=True,
)


def _register_commands() -> None:
    from app.commands.ingest import ingest_app, sources_app
    from app.commands.plan import plan_app, profile_app, report_app
    from app.commands.prices import prices_app, stores_app
    from app.commands.recipes import recipes_app

    app.add_typer(recipes_app, name="recipes")
    app.add_typer(profile_app, name="profile")
    app.add_typer(stores_app, name="stores")
    app.add_typer(prices_app, name="prices")
    app.add_typer(plan_app, name="plan")
    app.add_typer(report_app, name="report")
    app.add_typer(sources_app, name="sources")
    app.add_typer(ingest_app, name="ingest")


_register_commands()


def _bootstrap() -> None:
    try:
        settings = load_settings()
    except ValueError as exc:
        # Кривой config.toml (BOM, синтаксис, неизвестный ключ) — без трейсбека (E2E-08).
        typer.echo(f"Ошибка конфигурации: {exc}", err=True)
        raise typer.Exit(code=1) from exc
    ensure_dirs(settings)
    setup_native_libs(settings)
    setup_logging(settings)


@app.callback()
def bootstrap(context: typer.Context) -> None:
    """Общая настройка журналов для всех групп команд."""
    from app.commands.common import bind_database_context

    bind_database_context(context)
    _bootstrap()


def _documents_with_empty_names(factory: sessionmaker[Session]) -> list[str]:
    """Список сохранённых документов с пустыми именами/названиями (E2E-07).

    Только сообщает о legacy-мусоре; данные не переписываются. Битые документы,
    которые не читаются как JSON, пропускаются — их видно по журналу.
    """
    from sqlalchemy import select

    from app.db.models import IngredientRow, RecipeRow, ToolRow

    found: list[str] = []
    with factory() as session:
        ingredients = session.execute(
            select(IngredientRow.id, IngredientRow.document_json)
        ).all()
        for row_id, document_json in ingredients:
            if not _document_text(document_json, "name"):
                found.append(f"продукт #{row_id}")
        tools = session.execute(select(ToolRow.id, ToolRow.document_json)).all()
        for tool_id, document_json in tools:
            if not _document_text(document_json, "name") or not _document_text(document_json, "id"):
                found.append(f"инструмент #{tool_id}")
        recipes = session.execute(select(RecipeRow.id, RecipeRow.document_json)).all()
        for row_id, document_json in recipes:
            if not _document_text(document_json, "title_ru"):
                found.append(f"рецепт #{row_id}")
    return found


def _document_text(document_json: str, field: str) -> str:
    """Значение строкового поля из JSON-документа или пустая строка."""
    try:
        document = json.loads(document_json)
    except ValueError:
        return ""
    if not isinstance(document, dict):
        return ""
    return str(document.get(field) or "").strip()


@app.command()
def doctor() -> None:
    """Проверка окружения: БД, миграции, шрифты, Pango, каталог."""
    _bootstrap()
    settings = load_settings()
    problems: list[str] = []

    db_path = settings.path("db_path")
    typer.echo(f"БД: {db_path} ({'есть' if db_path.exists() else 'будет создана'})")

    gtk_bin = settings.path("gtk_bin_dir")
    if sys.platform == "win32":
        dll = gtk_bin / "libpango-1.0-0.dll"
        if not dll.exists():
            problems.append(
                f"Нет Pango DLL ({dll}). Запустите: uv run python scripts/setup_gtk.py"
            )

    fonts = settings.path("fonts_dir") / "DejaVuSans.ttf"
    if not fonts.exists():
        problems.append(f"Нет шрифта {fonts}")

    try:
        from weasyprint import HTML  # noqa: F401
        typer.echo("WeasyPrint/Pango: OK")
    except Exception as exc:
        problems.append(f"WeasyPrint не загружается: {exc}")

    from sqlalchemy import select, text

    from app.commands.common import database_factory

    factory = database_factory()
    with factory() as session:
        version = session.execute(text("SELECT sqlite_version()")).fetchone()
        typer.echo(f"SQLite: {version[0] if version else '?'}")
    typer.echo("Миграции: применены")

    from app.db.models import ToolRow
    from app.services.recipes.tool_kinds import unclassified_tool_ids

    with factory() as session:
        stored_ids = list(session.scalars(select(ToolRow.id)))
    unknown = unclassified_tool_ids(stored_ids)
    if unknown:
        message = "инструменты без классификации: " + ", ".join(unknown)
        typer.secho(message, fg=typer.colors.YELLOW)
        log.warning(message)

    # E2E-07: старый мусор с пустыми именами только показываем, не исправляя.
    empty_names = _documents_with_empty_names(factory)
    if empty_names:
        message = "документы с пустыми именами (исправьте вручную): " + "; ".join(empty_names)
        typer.secho(message, fg=typer.colors.YELLOW)
        log.warning(message)

    if problems:
        for p in problems:
            typer.secho(f"ПРОБЛЕМА: {p}", fg=typer.colors.RED)
        raise typer.Exit(code=1)
    typer.secho("doctor: всё в порядке", fg=typer.colors.GREEN)


@app.command()
def serve(
    host: str = typer.Option("127.0.0.1", help="Loopback или частный LAN-IP при lan_access=true"),
    port: int = typer.Option(8000),
) -> None:
    """Запуск веб-приложения (один локальный процесс)."""
    _bootstrap()
    settings = load_settings()
    lan_access = settings.get("lan_access")
    if not isinstance(lan_access, bool):
        typer.secho("lan_access должен быть true или false", fg=typer.colors.RED, err=True)
        raise typer.Exit(code=1)
    from app.web.security import is_lan_host, is_loopback_host

    loopback = host == "localhost" or is_loopback_host(host)
    if not loopback:
        if not lan_access:
            typer.secho(
                "Для доступа по локальной сети установите lan_access = true в config.toml",
                fg=typer.colors.RED, err=True,
            )
            raise typer.Exit(code=1)
        if host not in ("0.0.0.0", "::") and not is_lan_host(host):
            typer.secho("Разрешён только loopback или частный LAN-адрес", fg=typer.colors.RED, err=True)
            raise typer.Exit(code=1)
    import uvicorn

    log.info("serve: http://%s:%d", host, port)
    uvicorn.run("app.main:app", host=host, port=port, log_level="info")


@app.command()
def backup() -> None:
    """Резервная копия БД (SQLite Online Backup API, последние 8 копий)."""
    _bootstrap()
    from app.db.backup import backup_db
    from app.db.maintenance import application_lock

    settings = load_settings()
    with application_lock(settings.path("db_path"), shared=True):
        target = backup_db(
            settings.path("db_path"),
            settings.path("backup_dir"),
            int(settings.get("backup_keep")),
        )
    typer.echo(f"Копия: {target}")


@app.command()
def restore(
    file: Path = typer.Option(..., "--file", "-f", help="Файл копии .db"),
    yes: bool = typer.Option(False, "--yes", help="Без подтверждения"),
) -> None:
    """Восстановление БД из копии (приложение должно быть остановлено)."""
    _bootstrap()
    from app.db.backup import restore_db

    settings = load_settings()
    if not yes:
        typer.confirm(
            "Приложение остановлено? Текущая база будет сохранена перед заменой.",
            abort=True,
        )
    saved = restore_db(file, settings.path("db_path"), settings.path("backup_dir"))
    typer.echo(f"Восстановлено. Прежняя база: {saved}")


@app.command()
def version() -> None:
    """Версия приложения и алгоритма."""
    _bootstrap()
    settings = load_settings()
    typer.echo(f"mp 0.1.0, algorithm {settings.get('algorithm_version')}")


def main() -> None:
    _bootstrap()
    try:
        app()
    except Exception:
        log.exception("CLI command failed")
        raise


if __name__ == "__main__":
    main()
