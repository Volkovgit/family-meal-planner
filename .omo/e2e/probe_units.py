from __future__ import annotations

import json
import sqlite3
from collections import Counter, defaultdict

conn = sqlite3.connect("file:.omo/e2e/e2e.db?mode=ro", uri=True)
ing = {i: json.loads(d) for i, d in conn.execute("select id, document_json from ingredients")}

# единицы, в которых ингредиенты встречаются в рецептах
usage: dict[int, Counter] = defaultdict(Counter)
for rid, dj in conn.execute("select id, document_json from recipes"):
    doc = json.loads(dj)
    for item in doc.get("ingredients") or []:
        usage[item["ingredient_id"]][item["unit"]] += 1

bad = []
for iid, counter in usage.items():
    target = ing[iid]["unit"]
    units = set(counter)
    if units != {target}:
        bad.append((iid, ing[iid]["name"], target, dict(counter)))
print("ингредиенты с несовпадающими единицами:", len(bad))
for row in bad[:20]:
    print(" ", row)

print("\nгде unit='ml' у ингредиентов, используемых в g:", sum(
    1 for iid, c in usage.items() if ing[iid]["unit"] == "ml" and "g" in c))
