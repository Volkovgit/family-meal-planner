"""Разведка accept.db: что уже есть (только чтение)."""
from __future__ import annotations

import json
import sqlite3

conn = sqlite3.connect("file:.omo/e2e/accept.db?mode=ro", uri=True)
rows = conn.execute(
    "select w.week_key, w.version, p.id, p.revision, p.state, p.is_active from week_requests w "
    "left join plans p on p.week_request_id = w.id order by w.week_key, p.revision"
).fetchall()
print("plans rows:", len(rows))
for r in rows[-20:]:
    print("  ", r)
print("recipes:", conn.execute("select count(*) from recipes").fetchone())
print("ingredients:", conn.execute("select count(*) from ingredients").fetchone())
print("profiles:", conn.execute("select count(*) from family_profile").fetchone())
for row in conn.execute("select id, document_json from family_profile"):
    doc = json.loads(row[1])
    print("profile", row[0], [m.get("label") for m in doc.get("members", [])], doc.get("available_tool_ids"))
print("tools:", [json.loads(r[1]).get("name") for r in conn.execute("select id, document_json from tools")])
