"""Разбор «Минимум» с учётом базового инвентаря: какие рецепты и их калорийность."""
from __future__ import annotations

import json
import sqlite3

from app.services.recipes.tool_kinds import INVENTORY_TOOL_IDS

conn = sqlite3.connect("file:.omo/e2e/accept2.db?mode=ro", uri=True)
allowed = {"pan", "stove"} | set(INVENTORY_TOOL_IDS)
rows = []
for rid, raw in conn.execute("select id, document_json from recipes"):
    doc = json.loads(raw)
    if doc.get("status") != "approved":
        continue
    if set(doc.get("tool_ids") or []) - allowed:
        continue
    kcal = (doc.get("nutrition") or {}).get("per_portion", {}).get("kcal")
    rows.append((rid, tuple(doc.get("meals") or []), kcal, doc.get("title_ru"),
                 sorted(set(doc.get("tool_ids") or []) - allowed)))
print("доступно рецептов:", len(rows))
for row in rows:
    print(" ", row[0], row[1], "ккал:", row[2], "|", row[3])
