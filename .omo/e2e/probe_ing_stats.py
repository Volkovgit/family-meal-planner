from __future__ import annotations

import json
import sqlite3
from collections import Counter

conn = sqlite3.connect("file:.omo/e2e/e2e.db?mode=ro", uri=True)
rows = [(i, json.loads(d)) for i, d in conn.execute("select id, document_json from ingredients")]
print("всего ингредиентов:", len(rows))
print("с grams_per_piece:", sum(1 for _, d in rows if d.get("grams_per_piece")))
print("с density:", sum(1 for _, d in rows if d.get("density_g_per_ml")))
print("unit:", Counter(d.get("unit") for _, d in rows))
print("\nпримеры с коэффициентами:")
for i, d in rows:
    if d.get("grams_per_piece") or d.get("density_g_per_ml"):
        print(" ", i, d["name"], "unit=", d["unit"], "g/pcs=", d.get("grams_per_piece"),
              "dens=", d.get("density_g_per_ml"))
