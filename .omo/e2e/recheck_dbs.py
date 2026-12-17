"""Probe: есть ли принятые планы в других копиях БД."""
from __future__ import annotations

import sqlite3
import sys
from pathlib import Path

for name in ("accept.db", "accept2.db", "accept3.db", "run2.db"):
    path = Path(".omo/e2e") / name
    if not path.exists():
        continue
    con = sqlite3.connect(f"file:{path}?mode=ro", uri=True)
    try:
        rows = con.execute(
            "select id, state, is_active, week_request_id, request_version from plans "
            "where state != 'draft' order by id limit 10").fetchall()
        print(f"{name}: принятых/активных {len(rows)}; примеры {rows[:6]}")
    except Exception as exc:  # noqa: BLE001
        print(name, "ERR", exc)
    finally:
        con.close()
