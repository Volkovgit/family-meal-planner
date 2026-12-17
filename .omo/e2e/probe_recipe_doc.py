from __future__ import annotations

import json
import sqlite3

conn = sqlite3.connect("file:.omo/e2e/e2e.db?mode=ro", uri=True)
row = conn.execute("select document_json from recipes limit 1").fetchone()
doc = json.loads(row[0])
print(json.dumps(doc, ensure_ascii=False, indent=1)[:4000])
