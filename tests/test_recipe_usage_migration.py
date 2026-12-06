"""Миграция журнала использования рецептов recipe_usage."""
from __future__ import annotations

import sqlite3
from contextlib import closing
from pathlib import Path

import pytest
from alembic import command
from alembic.config import Config
from sqlalchemy import inspect

from app.db.session import make_engine


def _upgrade(db_path: Path) -> None:
    cfg = Config("alembic.ini")
    cfg.set_main_option("sqlalchemy.url", f"sqlite:///{db_path}")
    cfg.attributes["backup_dir"] = db_path.parent / "backups"
    command.upgrade(cfg, "head")


def test_recipe_usage_table_exists(tmp_path: Path) -> None:
    db_path = tmp_path / "m.db"
    _upgrade(db_path)
    engine = make_engine(db_path)
    inspector = inspect(engine)
    tables = set(inspector.get_table_names())
    engine.dispose()
    assert "recipe_usage" in tables
    assert {
        "id", "recipe_id", "plan_id", "week_key", "used_at", "servings",
    } <= {column["name"] for column in inspector.get_columns("recipe_usage")}


def test_recipe_usage_unique_plan_recipe(tmp_path: Path) -> None:
    db_path = tmp_path / "m.db"
    _upgrade(db_path)
    with closing(sqlite3.connect(db_path)) as connection:
        connection.execute("PRAGMA foreign_keys=ON")
        connection.execute(
            "INSERT INTO week_requests (week_key, version, document_json, updated_at)"
            " VALUES ('2026-W50', 1, '{}', '2026-12-06T00:00:00+03:00')"
        )
        connection.execute(
            "INSERT INTO plans (week_request_id, request_version, revision, state,"
            " is_active, snapshot_json, created_at)"
            " VALUES (1, 1, 1, 'accepted', 1, '{}', '2026-12-06T00:00:00+03:00')"
        )
        connection.execute(
            "INSERT INTO recipes (source, source_id, revision, status, document_json)"
            " VALUES ('vkusvill', '1', 1, 'approved', '{}')"
        )
        connection.execute(
            "INSERT INTO recipe_usage (recipe_id, plan_id, week_key, used_at, servings)"
            " VALUES (1, 1, '2026-W50', '2026-12-06T00:00:00+00:00', '4')"
        )
        with pytest.raises(sqlite3.IntegrityError):
            connection.execute(
                "INSERT INTO recipe_usage (recipe_id, plan_id, week_key, used_at, servings)"
                " VALUES (1, 1, '2026-W50', '2026-12-06T00:00:00+00:00', '4')"
            )
