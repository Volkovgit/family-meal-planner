"""Проверка week_requests в accept.db."""
from __future__ import annotations

import json
import sqlite3

conn = sqlite3.connect("file:.omo/e2e/accept.db?mode=ro", uri=True)
print([r[1] for r in conn.execute("pragma table_info(week_requests)")])
for row in conn.execute(
    "select week_key, version, document_json from week_requests order by week_key"
):
    doc = json.loads(row[2])
    print(row[0], row[1], doc.get("start_date"), doc.get("duration_days"),
          "tools:", len(doc.get("available_tool_ids") or []), doc.get("no_repeat_days"))
