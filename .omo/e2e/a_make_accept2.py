"""Снимок рабочей базы run2.db → accept2.db (SQLite backup API, только чтение источника)."""
from __future__ import annotations

import sqlite3
from pathlib import Path

source = sqlite3.connect("file:.omo/e2e/run2.db?mode=ro", uri=True)
target_path = Path(".omo/e2e/accept2.db")
for suffix in ("", "-wal", "-shm", ".lock"):
    candidate = Path(str(target_path) + suffix)
    if candidate.exists():
        candidate.unlink()
target = sqlite3.connect(str(target_path))
source.backup(target)
target.execute("pragma journal_mode=wal")
target.commit()
target.close()
source.close()
check = sqlite3.connect(str(target_path))
print("ingredients:", check.execute("select count(*) from ingredients").fetchone())
print("recipes:", check.execute("select count(*) from recipes").fetchone())
print("density set:", check.execute(
    "select count(*) from ingredients where document_json like '%\"density_g_per_ml\": 1%'"
).fetchone())
print("plans:", check.execute("select count(*) from plans").fetchone())
print("integrity:", check.execute("pragma integrity_check").fetchone())
check.close()
