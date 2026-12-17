from __future__ import annotations

import json
import sqlite3

conn = sqlite3.connect("file:.omo/e2e/run2.db?mode=ro", uri=True)
for rid in (1, 3, 21, 2, 8):
    row = conn.execute("select document_json from recipes where id=?", (rid,)).fetchone()
    d = json.loads(row[0])
    print(rid, d["title_ru"][:40], "| portion_rules:", d.get("portion_rules"),
          "| scale_rules:", d.get("scale_rules"), "| base_servings:", d.get("base_servings"))
