from __future__ import annotations

import sqlite3

for db in (".omo/e2e/e2e.db", "data/e2e.db"):
    conn = sqlite3.connect(f"file:{db}?mode=ro", uri=True)
    print("==", db)
    for row in conn.execute("select week_key, version, id from week_requests order by id"):
        print("  week", row)
    for row in conn.execute(
        "select p.id, w.week_key, p.revision, p.state, p.is_active from plans p join week_requests w on w.id=p.week_request_id order by p.id"
    ):
        print("  plan", row)
    print("  checks:", conn.execute("select count(*) from shopping_checks").fetchone()[0])
