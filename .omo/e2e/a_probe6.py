"""Проверка данных accept2.db: плотность, граммы на штуку, единицы рецептов."""
from __future__ import annotations

import json
import sqlite3

conn = sqlite3.connect("file:.omo/e2e/accept2.db?mode=ro", uri=True)
for iid in (1, 2, 6, 7, 9, 26, 33, 115):
    doc = json.loads(conn.execute(
        "select document_json from ingredients where id=?", (iid,)).fetchone()[0])
    print(iid, doc["name"], doc["unit"], "density", doc.get("density_g_per_ml"),
          "gpp", doc.get("grams_per_piece"))
with_density = 0
with_gpp = 0
for (raw,) in conn.execute("select document_json from ingredients"):
    doc = json.loads(raw)
    with_density += doc.get("density_g_per_ml") is not None
    with_gpp += doc.get("grams_per_piece") is not None
print("ингредиентов:", conn.execute("select count(*) from ingredients").fetchone()[0],
      "с плотностью:", with_density, "с граммами/шт:", with_gpp)
print("week_requests:", [r[0] for r in conn.execute(
    "select week_key from week_requests order by week_key")])
