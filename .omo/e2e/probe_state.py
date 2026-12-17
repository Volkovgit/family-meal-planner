from __future__ import annotations

import json
import sqlite3

conn = sqlite3.connect("file:.omo/e2e/e2e.db?mode=ro", uri=True)
for table in ("family_profile", "week_requests", "plans"):
    print(f"\n== {table} ==")
    cols = [r[1] for r in conn.execute(f"pragma table_info({table})")]
    print("cols:", cols)
    for row in conn.execute(f"select * from {table}"):
        print(" ", row)

print("\n== family_profile doc ==")
for row in conn.execute("select document_json from family_profile"):
    doc = json.loads(row[0])
    print(json.dumps(doc, ensure_ascii=False, indent=1)[:2500])
