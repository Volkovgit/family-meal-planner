from __future__ import annotations

import hashlib
import json
import sqlite3
from pathlib import Path

for db in (".omo/e2e/backups/e2e-before-browser-20261206-192043.db", ".omo/e2e/e2e.db"):
    conn = sqlite3.connect(f"file:{Path(db).as_posix()}?mode=ro", uri=True)
    tables = sorted(r[0] for r in conn.execute("select name from sqlite_master where type='table'"))
    recipes = conn.execute("select id, document_json from recipes order by id").fetchall()
    ings = conn.execute("select id, document_json from ingredients order by id").fetchall()
    tools = conn.execute("select id, name from tools order by id").fetchall()
    digest = hashlib.sha256(
        ("".join(r[1] for r in recipes) + "".join(map(str, ings)) + str(tools)).encode()
    ).hexdigest()[:16]
    print("==", db)
    print("   tables:", tables)
    print("   recipes:", len(recipes), "ingredients:", len(ings), "tools:", len(tools),
          "отпечаток каталога:", digest)
    print("   plans:", conn.execute("select count(*) from plans").fetchone()[0],
          "weeks:", [r[0] for r in conn.execute("select week_key from week_requests")],
          "checks:", conn.execute("select count(*) from shopping_checks").fetchone()[0],
          "profile:", conn.execute("select count(*) from family_profile").fetchone()[0])
    print("   integrity:", conn.execute("pragma integrity_check").fetchone()[0])
