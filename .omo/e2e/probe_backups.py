from __future__ import annotations

import json
import sqlite3
from collections import Counter
from pathlib import Path

for db in sorted(Path(".omo/e2e/backups").glob("*.db")):
    conn = sqlite3.connect(f"file:{db.as_posix()}?mode=ro", uri=True)
    rows = [(i, json.loads(d)) for i, d in conn.execute("select id, document_json from ingredients")]
    print(db.name, "ингредиентов:", len(rows),
          "g/pcs:", sum(1 for _, d in rows if d.get("grams_per_piece")),
          "dens:", sum(1 for _, d in rows if d.get("density_g_per_ml")),
          "рецептов:", conn.execute("select count(*) from recipes").fetchone()[0],
          "планов:", conn.execute("select count(*) from plans").fetchone()[0])
