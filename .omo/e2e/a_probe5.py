"""Профиль и его инструменты в accept.db."""
from __future__ import annotations

import json
import sqlite3

conn = sqlite3.connect("file:.omo/e2e/accept.db?mode=ro", uri=True)
for row in conn.execute("select id, document_json from family_profile"):
    doc = json.loads(row[1])
    print("id", row[0])
    print(" members:", [(m.get("label"), m.get("kcal_target")) for m in doc.get("members", [])])
    print(" tools:", len(doc.get("available_tool_ids") or []), doc.get("available_tool_ids"))
    print(" no_repeat_days:", doc.get("no_repeat_days"))
