"""Реальные CLI-процессы: обслуживание не пересекается с доступом к БД."""
from __future__ import annotations

import json
import multiprocessing
import os
import sqlite3
from contextlib import closing, contextmanager
from pathlib import Path

import pytest
from alembic import command
from alembic.config import Config
from typer.testing import CliRunner

from app import cli
from app.config import DEFAULTS, Settings
from app.db.backup import backup_db
from app.db.migrate import initialize_database
from app.db.session import make_engine, make_session_factory, session_scope
from app.services.recipes.service import CatalogService
from tests.factories import make_recipe


def _paused_cli(mode, config_path, edit_path, copy_path, db_path, connection):
    os.environ["MP_CONFIG"] = str(config_path)
    cli._bootstrap = lambda: None
    if mode == "edit":
        original_echo = cli.typer.echo

        def echo(message=None, *args, **kwargs):
            if str(message).startswith("#") and "ревизия" in str(message):
                connection.send("held")
                assert connection.recv() == "release"
            return original_echo(message, *args, **kwargs)

        cli.typer.echo = echo
        arguments = ["recipes", "edit", "--file", str(edit_path)]
    else:
        original_replace = os.replace

        def replace(source, target):
            if Path(target).resolve() == db_path.resolve():
                connection.send("held")
                assert connection.recv() == "release"
            return original_replace(source, target)

        os.replace = replace
        arguments = ["restore", "--file", str(copy_path), "--yes"]
    result = CliRunner().invoke(cli.app, arguments)
    assert result.exit_code == 0, (result.output, repr(result.exception))
    connection.close()


@contextmanager
def _holding_cli(mode, paths):
    context = multiprocessing.get_context("spawn")
    parent, child = context.Pipe()
    process = context.Process(target=_paused_cli, args=(mode, *paths, child))
    process.start()
    child.close()
    try:
        assert parent.poll(15), "CLI не достиг синхронизационной точки"
        assert parent.recv() == "held"
        yield
    finally:
        if process.is_alive():
            parent.send("release")
        process.join(15)
        if process.is_alive():
            process.terminate()
            process.join(5)
        parent.close()
        assert process.exitcode == 0


@pytest.fixture
def maintenance_case(tmp_path, monkeypatch):
    db_path = tmp_path / "cli.db"
    backup_dir = tmp_path / "backups"
    config_path = tmp_path / "config.toml"
    config_path.write_text(
        f"db_path = {json.dumps(str(db_path))}\nbackup_dir = {json.dumps(str(backup_dir))}\n",
        encoding="utf-8",
    )
    monkeypatch.setenv("MP_CONFIG", str(config_path))
    monkeypatch.setattr(cli, "_bootstrap", lambda: None)
    settings = Settings(values={**DEFAULTS, "db_path": str(db_path), "backup_dir": str(backup_dir)})
    initialize_database(settings)
    engine = make_engine(db_path)
    with session_scope(make_session_factory(engine)) as session:
        recipe = CatalogService(session).add_recipe(make_recipe())
    engine.dispose()
    copy_path = backup_db(db_path, backup_dir)
    edited = recipe.model_copy(update={"title_ru": "Изменённый рецепт"})
    edit_path = tmp_path / "edit.json"
    edit_path.write_text(edited.model_dump_json(), encoding="utf-8")
    return (config_path, edit_path, copy_path, db_path), recipe.title_ru, edited.title_ru


def _title(path):
    with closing(sqlite3.connect(path)) as connection:
        document = connection.execute("SELECT document_json FROM recipes").fetchone()[0]
    return json.loads(document)["title_ru"]


def test_cli_holds_shared_lock_after_commit_until_command_exits(maintenance_case):
    paths, original, edited = maintenance_case
    _, _, copy_path, db_path = paths
    with _holding_cli("edit", paths):
        assert _title(db_path) == edited
        # Общая блокировка не запрещает другой обычный CLI-процесс/команду.
        read = CliRunner().invoke(cli.app, ["recipes", "stats"])
        assert read.exit_code == 0, (read.output, read.exception)
        blocked = CliRunner().invoke(cli.app, ["restore", "--file", str(copy_path), "--yes"])
        assert blocked.exit_code != 0
        assert isinstance(blocked.exception, RuntimeError)
        assert "База используется" in str(blocked.exception)
        assert not list(db_path.parent.glob("backups/pre-restore-*.db"))
        config = Config("alembic.ini")
        config.set_main_option("sqlalchemy.url", f"sqlite:///{db_path}")
        with pytest.raises(RuntimeError, match="База используется"):
            command.upgrade(config, "head")
        assert _title(db_path) == edited
    restored = CliRunner().invoke(cli.app, ["restore", "--file", str(copy_path), "--yes"])
    assert restored.exit_code == 0, (restored.output, restored.exception)
    assert _title(db_path) == original
    safety = list(db_path.parent.glob("backups/pre-restore-*.db"))
    assert len(safety) == 1
    assert _title(safety[0]) == edited


def test_restore_excludes_cli_write_until_replacement_finishes(maintenance_case):
    paths, original, edited = maintenance_case
    _, edit_path, _, db_path = paths
    result = CliRunner().invoke(cli.app, ["recipes", "edit", "--file", str(edit_path)])
    assert result.exit_code == 0, (result.output, result.exception)
    with _holding_cli("restore", paths):
        assert _title(db_path) == edited
        blocked = CliRunner().invoke(cli.app, ["recipes", "edit", "--file", str(edit_path)])
        assert blocked.exit_code != 0
        assert isinstance(blocked.exception, RuntimeError)
        assert "База используется" in str(blocked.exception)
        safety = list(db_path.parent.glob("backups/pre-restore-*.db"))
        assert len(safety) == 1
        assert _title(safety[0]) == edited
    assert _title(db_path) == original
    assert _title(safety[0]) == edited
