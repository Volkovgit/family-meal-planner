"""Разведка: единицы ингредиентов 1,2,6,7,9,26,33,115 и источник QuantityError."""
from __future__ import annotations

import json
import sqlite3
from decimal import Decimal

from app.services.shopping.requirements import convert_quantity
from app.services.contracts import Ingredient

conn = sqlite3.connect("file:.omo/e2e/accept.db?mode=ro", uri=True)
ingredients = {}
for rid, doc_json in conn.execute("select id, document_json from ingredients"):
    ingredients[rid] = json.loads(doc_json)
for iid in (1, 2, 6, 7, 9, 26, 33, 115):
    doc = ingredients.get(iid)
    print(iid, doc.get("name"), "unit=", doc.get("unit"), "density=", doc.get("density"))

print("\nрецепты, где эти ингредиенты в другой единице:")
approved = []
for rid, doc_json in conn.execute("select id, document_json from recipes"):
    doc = json.loads(doc_json)
    if doc.get("status") != "approved":
        continue
    bad = []
    for item in doc.get("ingredients") or []:
        iid = item.get("ingredient_id")
        unit = item.get("unit")
        target = (ingredients.get(iid) or {}).get("unit")
        if target and unit != target:
            try:
                convert_quantity(Decimal(str(item.get("quantity"))), unit, target, Ingredient.model_validate(ingredients[iid]))
            except Exception as exc:  # noqa: BLE001
                bad.append((iid, unit, target, str(exc)[:60]))
    if bad:
        approved.append((rid, doc.get("title_ru"), bad))
print(len(approved))
for row in approved[:10]:
    print(" ", row)
