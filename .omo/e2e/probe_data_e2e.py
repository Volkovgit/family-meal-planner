from __future__ import annotations

import json
import sqlite3

conn = sqlite3.connect("file:data/e2e.db?mode=ro", uri=True)
rows = [(i, json.loads(d)) for i, d in conn.execute("select id, document_json from ingredients")]
print("всего:", len(rows), "g/pcs:", sum(1 for _, d in rows if d.get("grams_per_piece")),
      "dens:", sum(1 for _, d in rows if d.get("density_g_per_ml")))
for i, d in rows:
    if d.get("grams_per_piece") or d.get("density_g_per_ml"):
        print(" ", i, d["name"], d["unit"], "g/pcs=", d.get("grams_per_piece"), "dens=", d.get("density_g_per_ml"))
print("\nplans:")
for row in conn.execute("select id, revision, state, is_active from plans"):
    print(" ", row)
print("\nweeks:")
for row in conn.execute("select id, week_key, version from week_requests"):
    print(" ", row)
