from __future__ import annotations

import json
import sqlite3

conn = sqlite3.connect("file:.omo/e2e/e2e.db?mode=ro", uri=True)
rows = list(conn.execute("select id, document_json from recipes"))
for rid, doc_json in rows:
    doc = json.loads(doc_json)
    meta = doc.get("metadata") or {}
    print(rid, "|", doc["title_ru"][:52], "|", meta.get("meal_types"), "|", meta.get("primary_meal"))
