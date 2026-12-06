"""Единая точка запуска Alembic с настройками выбранной базы."""
from __future__ import annotations

import sqlite3
from collections.abc import Iterator
from contextlib import closing, contextmanager

from alembic import command
from alembic.config import Config
from alembic.script import ScriptDirectory

from app.config import Settings, ensure_dirs
from app.db.maintenance import application_lock


def initialize_database(settings: Settings) -> None:
    """Применяет миграции; env.py делает Backup API перед изменением существующей базы."""
    ensure_dirs(settings)
    config = Config(str(settings.root / "alembic.ini"))
    config.set_main_option("script_location", str(settings.root / "app/db/migrations"))
    config.set_main_option("sqlalchemy.url", f"sqlite:///{settings.path('db_path')}")
    config.attributes["backup_dir"] = settings.path("backup_dir")
    config.attributes["backup_keep"] = int(settings.get("backup_keep"))
    config.attributes["configure_logging"] = False
    with application_lock(settings.path("db_path"), shared=True):
        path = settings.path("db_path")
        if path.exists():
            with closing(sqlite3.connect(f"{path.resolve().as_uri()}?mode=ro", uri=True)) as connection:
                has_version = connection.execute(
                    "SELECT 1 FROM sqlite_master WHERE type='table' AND name='alembic_version'"
                ).fetchone()
                if has_version:
                    current = {
                        row[0] for row in connection.execute("SELECT version_num FROM alembic_version")
                    }
                    if current == set(ScriptDirectory.from_config(config).get_heads()):
                        return
    command.upgrade(config, "head")


@contextmanager
def database_access(settings: Settings) -> Iterator[None]:
    """Миграции до подключения; shared-lock остаётся до закрытия всех соединений."""
    initialize_database(settings)
    with application_lock(settings.path("db_path"), shared=True):
        # Restore мог завершиться между инициализацией и получением shared-lock.
        # Повторная проверка не меняет готовую схему; устаревшая требует EX-lock.
        initialize_database(settings)
        yield
