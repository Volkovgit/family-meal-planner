from __future__ import annotations

import sqlite3
from pathlib import Path

for db in (".omo/e2e/e2e.db", "data/e2e.db"):
    conn = sqlite3.connect(f"file:{Path(db).as_posix()}?mode=ro", uri=True)
    try:
        plans = conn.execute("select count(*) from plans").fetchone()[0]
        weeks = [r[0] for r in conn.execute("select week_key from week_requests order by id")]
        ings = conn.execute("select count(*) from ingredients").fetchone()[0]
    except Exception as exc:  # noqa: BLE001
        print(db, "ERR", exc)
        continue
    print(db, "plans:", plans, "ingredients:", ings, "weeks:", weeks)
