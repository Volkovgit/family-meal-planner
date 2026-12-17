"""Probe: что лежит в БД recheck.db — планы, статусы, недели."""
from __future__ import annotations

import sqlite3
from pathlib import Path

path = Path(".omo/e2e/recheck.db")
con = sqlite3.connect(path)
tables = [r[0] for r in con.execute(
    "select name from sqlite_master where type='table' order by name")]
print("tables:", tables)
for table in tables:
    if "plan" in table or "menu" in table or "request" in table:
        cols = [r[1] for r in con.execute(f"pragma table_info({table})")]
        print(f"\n{table}: {cols}")
        rows = con.execute(f"select * from {table} limit 8").fetchall()
        for row in rows:
            short = [str(v)[:70] for v in row]
            print("  ", short)
