from __future__ import annotations

import json
import sqlite3

conn = sqlite3.connect("file:.omo/e2e/e2e.db?mode=ro", uri=True)
cols = [r[1] for r in conn.execute("pragma table_info(ingredients)")]
print("cols:", cols)
for iid in (1, 2, 6, 7, 9, 26, 33, 115):
    row = conn.execute("select document_json from ingredients where id=?", (iid,)).fetchone()
    if not row:
        print(iid, "НЕТ")
        continue
    doc = json.loads(row[0])
    print(iid, json.dumps({k: doc.get(k) for k in ("name", "unit", "department", "density_g_per_ml",
                                                   "grams_per_piece", "composition_reviewed")},
                          ensure_ascii=False))
