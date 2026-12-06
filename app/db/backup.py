"""Резервное копирование и восстановление через SQLite Online Backup API.

Копирование работающей базы файлом в WAL-режиме запрещено (01 §5):
только sqlite3.Connection.backup. Хранятся последние N успешных копий.
"""
from __future__ import annotations

import os
import sqlite3
from contextlib import closing
from datetime import datetime
from pathlib import Path
from zoneinfo import ZoneInfo

from app.db.maintenance import application_lock
from app.log import get_logger

log = get_logger(__name__)

TZ = ZoneInfo("Europe/Moscow")
BACKUP_PREFIX = "mp-backup-"


def backup_db(db_path: Path, backup_dir: Path, keep: int = 8) -> Path:
    """Создаёт согласованную копию базы, удаляет старые сверх keep."""
    if keep < 1:
        raise ValueError("Число сохраняемых копий должно быть положительным")
    if not db_path.exists():
        raise FileNotFoundError(f"База не найдена: {db_path}")
    backup_dir.mkdir(parents=True, exist_ok=True)
    stamp = datetime.now(TZ).strftime("%Y%m%d-%H%M%S-%f")
    target = backup_dir / f"{BACKUP_PREFIX}{stamp}.db"
    temporary = target.with_suffix(".partial")
    log.info("backup: %s -> %s", db_path, target)
    try:
        _copy_database(db_path, temporary)
        os.replace(temporary, target)
    except Exception:
        log.exception("backup failed: %s", db_path)
        temporary.unlink(missing_ok=True)
        raise
    _rotate(backup_dir, keep)
    log.info("backup готов: %s", target)
    return target


def _rotate(backup_dir: Path, keep: int) -> None:
    backups = sorted(backup_dir.glob(f"{BACKUP_PREFIX}*.db"))
    for old in backups[:-keep]:
        log.info("backup: удаляю старую копию %s", old)
        old.unlink()


def list_backups(backup_dir: Path) -> list[Path]:
    return sorted(backup_dir.glob(f"{BACKUP_PREFIX}*.db"))


def restore_db(backup_path: Path, db_path: Path, safety_dir: Path) -> Path:
    """Восстанавливает базу из копии. Приложение должно быть остановлено.

    Текущая база сохраняется в safety_dir; копия проверяется integrity_check
    до и после восстановления.
    """
    if not backup_path.exists():
        raise FileNotFoundError(f"Копия не найдена: {backup_path}")
    if backup_path.resolve() == db_path.resolve():
        raise ValueError("Нельзя восстановить базу из неё самой")
    with application_lock(db_path):
        safety_dir.mkdir(parents=True, exist_ok=True)
        stamp = datetime.now(TZ).strftime("%Y%m%d-%H%M%S-%f")
        temporary = db_path.with_name(f"{db_path.name}.{stamp}.restore")
        saved = safety_dir / f"pre-restore-{stamp}.db"
        try:
            _copy_database(backup_path, temporary)
            if db_path.exists():
                _copy_database(db_path, saved)
                _check_schema_compatible(db_path, temporary)
                with closing(sqlite3.connect(db_path, timeout=1)) as connection:
                    busy, _, _ = connection.execute("PRAGMA wal_checkpoint(TRUNCATE)").fetchone()
                    if busy:
                        raise RuntimeError("SQLite используется другим соединением; restore отменён")
                # Убираем WAL-файлы старой базы, чтобы не смешать состояния.
                # Только после успешного checkpoint: незаписанные данные не теряются.
                for suffix in ("-wal", "-shm"):
                    Path(str(db_path) + suffix).unlink(missing_ok=True)
            log.info("restore: %s -> %s", backup_path, db_path)
            os.replace(temporary, db_path)
        except Exception:
            log.exception("restore failed: %s", backup_path)
            raise
        finally:
            temporary.unlink(missing_ok=True)
        log.info("restore готов")
        return saved if saved.exists() else db_path


def _copy_database(source: Path, target: Path) -> None:
    connection = sqlite3.connect(f"{source.resolve().as_uri()}?mode=ro", uri=True)
    try:
        result = connection.execute("PRAGMA integrity_check").fetchone()
        if result != ("ok",):
            raise RuntimeError(f"Копия повреждена: {result}")
        destination = sqlite3.connect(target)
        try:
            connection.backup(destination)
            result = destination.execute("PRAGMA integrity_check").fetchone()
            if result != ("ok",):
                raise RuntimeError(f"integrity_check копии не пройден: {result}")
        finally:
            destination.close()
    finally:
        connection.close()


def _check_schema_compatible(current: Path, replacement: Path) -> None:
    """Случайный корректный SQLite-файл не должен уничтожить прикладную схему."""
    with closing(sqlite3.connect(current)) as connection:
        current_tables = {row[0] for row in connection.execute(
            "SELECT name FROM sqlite_master WHERE type='table'"
        )}
    with closing(sqlite3.connect(replacement)) as connection:
        replacement_tables = {row[0] for row in connection.execute(
            "SELECT name FROM sqlite_master WHERE type='table'"
        )}
    if "week_requests" in current_tables and not current_tables <= replacement_tables:
        raise ValueError("Копия не содержит полную схему приложения")
