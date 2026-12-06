"""M0: backup через SQLite Online Backup API и восстановление."""
from __future__ import annotations

import sqlite3
from pathlib import Path

import pytest

from app.db.backup import backup_db, list_backups, restore_db


def _make_db(path: Path, marker: str) -> None:
    conn = sqlite3.connect(path)
    conn.execute("PRAGMA journal_mode=WAL")
    conn.execute("CREATE TABLE t (v TEXT)")
    conn.execute("INSERT INTO t VALUES (?)", (marker,))
    conn.commit()
    conn.close()


def _read_marker(path: Path) -> str:
    conn = sqlite3.connect(path)
    row = conn.execute("SELECT v FROM t").fetchone()
    conn.close()
    return row[0]


def test_backup_with_active_wal(tmp_path: Path):
    db = tmp_path / "live.db"
    _make_db(db, "v1")
    # Держим открытое соединение с WAL — backup обязан работать.
    live = sqlite3.connect(db)
    live.execute("INSERT INTO t VALUES ('v2')")
    live.commit()

    target = backup_db(db, tmp_path / "backups")
    live.close()

    assert target.exists()
    conn = sqlite3.connect(target)
    rows = {r[0] for r in conn.execute("SELECT v FROM t")}
    conn.close()
    assert rows == {"v1", "v2"}


def test_backup_rotation_keeps_last_n(tmp_path: Path):
    db = tmp_path / "live.db"
    _make_db(db, "v1")
    backups_dir = tmp_path / "backups"

    for _ in range(5):
        backup_db(db, backups_dir, keep=3)
    assert len(list_backups(backups_dir)) == 3


def test_restore_replaces_db_and_saves_current(tmp_path: Path):
    db = tmp_path / "live.db"
    _make_db(db, "old")
    copy = backup_db(db, tmp_path / "backups")

    # Меняем живую базу после копии.
    conn = sqlite3.connect(db)
    conn.execute("UPDATE t SET v = 'new'")
    conn.commit()
    conn.close()

    saved = restore_db(copy, db, tmp_path / "safety")
    assert _read_marker(db) == "old"
    assert saved.exists()
    assert _read_marker(saved) == "new"


def test_restore_rejects_missing_backup(tmp_path: Path):
    with pytest.raises(FileNotFoundError):
        restore_db(tmp_path / "no.db", tmp_path / "live.db", tmp_path / "s")


def test_restore_refuses_running_application(tmp_path: Path):
    from app.db.maintenance import application_lock

    db = tmp_path / "live.db"
    _make_db(db, "current")
    copy = backup_db(db, tmp_path / "backups")
    with application_lock(db), pytest.raises(RuntimeError, match="остановите"):
        restore_db(copy, db, tmp_path / "safety")
    assert _read_marker(db) == "current"


def test_corrupt_backup_does_not_change_live_database(tmp_path: Path):
    db = tmp_path / "live.db"
    _make_db(db, "current")
    corrupt = tmp_path / "corrupt.db"
    corrupt.write_bytes(b"not a sqlite database")
    with pytest.raises(sqlite3.DatabaseError):
        restore_db(corrupt, db, tmp_path / "safety")
    assert _read_marker(db) == "current"


def test_savepoint_release_does_not_commit_outer_transaction(tmp_path: Path):
    from sqlalchemy import text

    from app.db.session import make_engine

    engine = make_engine(tmp_path / "transaction.db")
    with engine.begin() as connection:
        connection.execute(text("CREATE TABLE t(v TEXT)"))
    with engine.connect() as connection:
        outer = connection.begin()
        nested = connection.begin_nested()
        connection.execute(text("INSERT INTO t VALUES ('must roll back')"))
        nested.commit()
        outer.rollback()
    with engine.connect() as connection:
        assert connection.execute(text("SELECT COUNT(*) FROM t")).scalar_one() == 0
    engine.dispose()
