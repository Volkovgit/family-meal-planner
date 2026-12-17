from __future__ import annotations

import sqlite3
from pathlib import Path

for db in (".omo/e2e/backups/e2e-before-browser-20261206-192043.db",
           ".omo/e2e/e2e.db"):
    p = Path(db)
    print("==", db, p.stat().st_size if p.exists() else "НЕТ")
    if not p.exists():
        continue
    try:
        conn = sqlite3.connect(f"file:{p.as_posix()}?mode=ro", uri=True)
        print("   recipes:", conn.execute("select count(*) from recipes").fetchone()[0],
              "ingredients:", conn.execute("select count(*) from ingredients").fetchone()[0],
              "plans:", conn.execute("select count(*) from plans").fetchone()[0],
              "checks:", conn.execute("select count(*) from shopping_checks").fetchone()[0])
        print("   weeks:", [r[0] for r in conn.execute("select week_key from week_requests")])
        prof = conn.execute("select version, document_json from family_profile").fetchone()
        print("   profile v:", prof[0], "| tools:", len(__import__("json").loads(prof[1])["available_tool_ids"]))
    except Exception as exc:  # noqa: BLE001
        print("   ошибка:", exc)
