from __future__ import annotations

import json
import sqlite3
from collections import Counter

DB = ".omo/e2e/e2e.db"
conn = sqlite3.connect(f"file:{DB}?mode=ro", uri=True)

print("== tools table ==")
for row in conn.execute("select id, document_json from tools"):
    print(" ", row[0], json.loads(row[1]).get("name"))

need = Counter()
per_recipe = []
for rid, doc_json in conn.execute("select id, document_json from recipes"):
    doc = json.loads(doc_json)
    tools = doc.get("tool_ids") or []
    per_recipe.append((rid, doc.get("status"), tools))
    for t in tools:
        need[t] += 1

print("\n== требуемые tool_ids (по частоте) ==")
for t, n in need.most_common():
    print(f"  {t}: {n}")

print("\n== кол-во рецептов с пустым tool_ids ==")
print(sum(1 for _r, _s, t in per_recipe if not t))
print("== статусы ==", Counter(s for _r, s, _t in per_recipe))
print("\n== примеры (первые 5) ==")
for r in per_recipe[:5]:
    print(" ", r)
