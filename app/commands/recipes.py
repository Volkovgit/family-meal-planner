"""CLI-команды каталога: mp recipes ..."""
from __future__ import annotations

import json
from pathlib import Path

import typer
from sqlalchemy.orm import Session, sessionmaker

from app.commands.common import database_factory
from app.db.session import session_scope
from app.log import get_logger

log = get_logger(__name__)

recipes_app = typer.Typer(help="Каталог рецептов и справочники.")


def _factory() -> sessionmaker[Session]:
    return database_factory()


@recipes_app.command("seed-tools")
def seed_tools() -> None:
    """Залить справочник инструментов и преднаборы."""
    from app.services.recipes.seed_tools import seed

    with session_scope(_factory()) as s:
        seed(s)
    typer.echo("Справочник инструментов загружен")


@recipes_app.command("import")
def import_file(
    file: Path = typer.Option(..., "--file", "-f", exists=True),
) -> None:
    """Импорт RawRecipe из JSONL (общий формат парсера)."""
    from app.services.recipes.importer import import_jsonl

    with session_scope(_factory()) as s:
        report = import_jsonl(s, file)
    typer.echo(json.dumps(report, ensure_ascii=False, indent=2, default=str))


@recipes_app.command("review")
def review_queue() -> None:
    """Очередь карточек с неполными данными."""
    from app.services.recipes.service import CatalogService

    with session_scope(_factory()) as s:
        queue = CatalogService(s).needs_review_queue()
    if not queue:
        typer.echo("Очередь пуста")
        return
    for r in queue:
        typer.echo(f"#{r.id} [{r.status}] {r.title_ru}")
        for issue in r.issues:
            typer.echo(f"    - {issue}")


@recipes_app.command("approve")
def approve(recipe_id: int = typer.Option(..., "--id")) -> None:
    """Утвердить карточку (проверяет полноту по 02)."""
    from app.services.recipes.service import CatalogService

    with session_scope(_factory()) as s:
        try:
            recipe = CatalogService(s).approve_recipe(recipe_id)
        except ValueError as exc:
            typer.secho(str(exc), fg=typer.colors.RED)
            raise typer.Exit(code=1) from exc
    typer.echo(f"#{recipe.id} «{recipe.title_ru}» — approved")


@recipes_app.command("add")
def add_recipe(
    file: Path = typer.Option(..., "--file", "-f", exists=True,
                              help="JSON карточки Recipe"),
) -> None:
    """Добавить карточку из JSON-файла (ручной ввод)."""
    from app.services.contracts import Recipe
    from app.services.recipes.service import CatalogService

    recipe = Recipe.model_validate_json(file.read_text(encoding="utf-8"))
    with session_scope(_factory()) as s:
        saved = CatalogService(s).add_recipe(recipe)
    typer.echo(f"Добавлена карточка #{saved.id} [{saved.status}]")


@recipes_app.command("stats")
def stats() -> None:
    """Квоты approved 20/20/20 и дефицит."""
    from app.services.recipes.service import CatalogService

    with session_scope(_factory()) as s:
        report = CatalogService(s).stats()
    typer.echo(json.dumps(report, ensure_ascii=False, indent=2, default=str))


@recipes_app.command("edit")
def edit_recipe(file: Path = typer.Option(..., "--file", exists=True)) -> None:
    """Сохранить поля карточки с новой ревизией; отсутствующие поля остаются прежними."""
    from app.services.contracts import Recipe
    from app.services.recipes.service import CatalogService

    payload = json.loads(file.read_text(encoding="utf-8"))
    if not isinstance(payload, dict) or type(payload.get("id")) is not int:
        raise ValueError("Для редактирования нужен JSON-объект с id рецепта")
    with session_scope(_factory()) as session:
        catalog = CatalogService(session)
        current = catalog.get_recipe(payload["id"])
        updated = Recipe.model_validate({**current.model_dump(), **payload})
        saved = catalog.update_recipe(updated)
    typer.echo(f"#{saved.id}, ревизия {saved.revision}, {saved.status}")


@recipes_app.command("ingredient")
def add_ingredient(file: Path = typer.Option(..., "--file", exists=True)) -> None:
    """Добавить ингредиент из полного JSON-документа Ingredient."""
    from app.services.contracts import Ingredient
    from app.services.recipes.service import CatalogService

    ingredient = Ingredient.model_validate_json(file.read_text(encoding="utf-8"))
    with session_scope(_factory()) as session:
        saved = CatalogService(session).add_ingredient(ingredient)
    typer.echo(f"Ингредиент #{saved.id}: {saved.name}")


@recipes_app.command("import-bundle")
def import_bundle_file(file: Path = typer.Option(..., "--file", "-f", exists=True)) -> None:
    """Импортировать проверенные Recipe со справочниками; перенести ссылки в текущую БД."""
    from app.services.recipes.bundle import CatalogBundle, import_bundle

    bundle = CatalogBundle.model_validate_json(file.read_text(encoding="utf-8"))
    with session_scope(_factory()) as session:
        report = import_bundle(session, bundle)
    typer.echo(json.dumps(report, ensure_ascii=False, indent=2))


@recipes_app.command("import-vkusvill")
def import_vkusvill(
    directory: Path = typer.Option(None, "--dir", help="Каталог data/vkusvill"),
    approve: bool = typer.Option(False, "--approve", help="Утвердить полные карточки"),
) -> None:
    """Импорт собранных рецептов ВкусВилл (JSON сборщика) в каталог."""
    from app.config import load_settings
    from app.services.recipes.vkusvill_import import import_vkusvill_dir

    target = directory or load_settings().path("vkusvill_dir")
    if not target.is_dir():
        typer.secho(f"Нет каталога {target}: сначала запустите сборщик", fg=typer.colors.RED)
        raise typer.Exit(code=1)
    with session_scope(_factory()) as session:
        report = import_vkusvill_dir(session, target, approve=approve)
    typer.echo(json.dumps(report, ensure_ascii=False, indent=2))
    if report["errors"]:
        raise typer.Exit(code=1)


@recipes_app.command("usage")
def usage(top: int = typer.Option(20, "--top", help="Сколько строк показать")) -> None:
    """Статистика использования рецептов в принятых меню."""
    from app.services.recipes.service import CatalogService
    from app.services.recipes.usage import RecipeUsageService

    with session_scope(_factory()) as session:
        catalog = CatalogService(session)
        stats = RecipeUsageService(session).stats()
        rows = sorted(stats.values(), key=lambda item: (-item.times_used, item.recipe_id))[:top]
        titles = {recipe.id: recipe.title_ru for recipe in catalog.list_recipes()}
    if not rows:
        typer.echo("Рецепты ещё не использовались")
        return
    for row in rows:
        title = titles.get(row.recipe_id, f"#{row.recipe_id}")
        typer.echo(f"{row.times_used:>3}×  {title}  (последний раз: {row.last_used_at})")
