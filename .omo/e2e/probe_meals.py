from __future__ import annotations

import json
import sqlite3
from collections import Counter

conn = sqlite3.connect("file:.omo/e2e/e2e.db?mode=ro", uri=True)
tools = [r[0] for r in conn.execute("select id from tools")]
print("tools:", len(tools))

rows = list(conn.execute("select id, document_json from recipes"))
ok = [json.loads(d) for _i, d in rows if not (set(json.loads(d).get("tool_ids") or []) - set(tools))]
print("рецептов, проходящих со всеми инструментами:", len(ok), "из", len(rows))

meals = Counter()
for d in ok:
    meals[tuple(sorted(d.get("meals") or []))] += 1
print("распределение по приёмам:", dict(meals))

print("\nтолько завтрак:", [(d["id"], d["title_ru"]) for d in ok if set(d.get("meals") or []) == {"zavtrak"}][:10])
print("\nтолько ужин:", [(d["id"], d["title_ru"]) for d in ok if set(d.get("meals") or []) == {"uzhin"}][:10])

# группы продуктов / отделы
print("\nингредиентов:", conn.execute("select count(*) from ingredients").fetchone())
