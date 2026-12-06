"""Alembic env: URL берётся из настроек приложения (data/mp.db)."""
from __future__ import annotations

from logging.config import fileConfig
from pathlib import Path

from alembic import context
from alembic.migration import MigrationContext
from alembic.script import ScriptDirectory
from sqlalchemy import Engine, engine_from_config, inspect, pool

from app.config import load_settings
from app.db.backup import backup_db
from app.db.maintenance import application_lock
from app.db.models import Base

config = context.config
if config.config_file_name is not None and config.attributes.get("configure_logging", True):
    # disable_existing_loggers=False: иначе fileConfig глушит логгеры app.*
    fileConfig(config.config_file_name, disable_existing_loggers=False)

target_metadata = Base.metadata

db_url = config.get_section_option("alembic", "sqlalchemy.url") or (
    f"sqlite:///{load_settings().path('db_path')}"
)
config.set_main_option("sqlalchemy.url", db_url)


def run_migrations_offline() -> None:
    context.configure(
        url=config.get_main_option("sqlalchemy.url"),
        target_metadata=target_metadata,
        literal_binds=True,
        dialect_opts={"paramstyle": "named"},
    )
    with context.begin_transaction():
        context.run_migrations()


def run_migrations_online() -> None:
    connectable = engine_from_config(
        config.get_section(config.config_ini_section, {}),
        prefix="sqlalchemy.",
        poolclass=pool.NullPool,
    )
    path = connectable.url.database
    if not path or path == ":memory:":
        _migrate(connectable)
        return
    with application_lock(Path(path)):
        try:
            _migrate(connectable)
        finally:
            connectable.dispose()


def _migrate(connectable: Engine) -> None:
    with connectable.connect() as connection:
        current = MigrationContext.configure(connection).get_current_heads()
        heads = ScriptDirectory.from_config(config).get_heads()
        if set(current) != set(heads) and inspect(connection).get_table_names():
            path = connection.engine.url.database
            if path and path != ":memory:":
                backup_dir = config.attributes.get("backup_dir", Path(path).parent / "backups")
                keep = int(config.attributes.get("backup_keep", 8))
                backup_db(Path(path), Path(backup_dir), keep)
        connection.commit()
        context.configure(connection=connection, target_metadata=target_metadata)
        with context.begin_transaction():
            context.run_migrations()


if context.is_offline_mode():
    run_migrations_offline()
else:
    run_migrations_online()
