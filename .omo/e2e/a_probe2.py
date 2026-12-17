"""Разведка: рецепты без количеств, состав по пресетам инструментов (только чтение)."""
from __future__ import annotations

import json
import sqlite3
from collections import Counter

conn = sqlite3.connect("file:.omo/e2e/accept.db?mode=ro", uri=True)
missing = Counter()
per_recipe = []
approved = 0
for rid, doc_json in conn.execute("select id, document_json from recipes"):
    doc = json.loads(doc_json)
    if doc.get("status") != "approved":
        continue
    approved += 1
    bad = []
    for ing in doc.get("ingredients") or []:
        amount = ing.get("quantity")
        if amount in (None, "") or str(amount).strip() in ("", "None"):
            bad.append(ing.get("ingredient_id"))
    if bad:
        missing.update(bad)
        per_recipe.append((rid, doc.get("title_ru"), doc.get("meals"), len(doc.get("tool_ids") or []), bad))
print("approved:", approved, "с пустыми количествами:", len(per_recipe))
for row in per_recipe:
    print(" ", row)
print("частые ингредиенты:", missing.most_common(10))
