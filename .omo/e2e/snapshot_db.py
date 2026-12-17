"""Консистентная копия БД через sqlite backup API (без потери WAL)."""
from __future__ import annotations

import sqlite3
import sys
from pathlib import Path

src = Path(sys.argv[1])
dst = Path(sys.argv[2])
dst.parent.mkdir(parents=True, exist_ok=True)
if dst.exists():
    dst.unlink()
with sqlite3.connect(f"file:{src.as_posix()}?mode=ro", uri=True) as source:
    with sqlite3.connect(dst) as target:
        source.backup(target)
conn = sqlite3.connect(dst)
print("копия создана:", dst, dst.stat().st_size)
print("recipes:", conn.execute("select count(*) from recipes").fetchone()[0],
      "ingredients:", conn.execute("select count(*) from ingredients").fetchone()[0],
      "plans:", conn.execute("select count(*) from plans").fetchone()[0],
      "checks:", conn.execute("select count(*) from shopping_checks").fetchone()[0])
