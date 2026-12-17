from __future__ import annotations

import json
import sqlite3
from collections import Counter

conn = sqlite3.connect("file:.omo/e2e/run2.db?mode=ro", uri=True)
recipes = [json.loads(d) for _i, d in conn.execute("select id, document_json from recipes")]

PRESETS = {
    "Базовая кухня": ["stove", "pot", "pan", "knife", "board", "colander"],
    "С духовкой": ["oven", "stove", "pot", "pan", "knife", "board", "baking_dish", "colander", "whisk"],
    "Минимум": ["knife", "board", "pan"],
}
EXTRA = ["measuring_cup", "measuring_spoons", "kitchen_scale", "mixing_spoon", "bowl", "grater",
         "spoon", "lid", "refrigerator"]


def passes(tools: list[str]) -> list[int]:
    sel = set(tools)
    return [r["id"] for r in recipes if not (set(r.get("tool_ids") or []) - sel)]


print("=== пресеты как есть ===")
for name, tools in PRESETS.items():
    ok = passes(tools)
    meals = Counter()
    for r in recipes:
        if r["id"] in ok:
            for m in (r["metadata"].get("meal_types") or []):
                meals[m] += 1
    print(f"{name}: рецептов {len(ok)}/60, по приёмам {dict(meals)}")

print("\n=== пресет + мерные приборы/посуда ===")
for name, tools in PRESETS.items():
    ok = passes(tools + EXTRA)
    meals = Counter()
    for r in recipes:
        if r["id"] in ok:
            for m in (r["metadata"].get("meal_types") or []):
                meals[m] += 1
    print(f"{name}+доп: рецептов {len(ok)}/60, по приёмам {dict(meals)}")

print("\n=== все 38 инструментов ===")
all_tools = [r[0] for r in conn.execute("select id from tools")]
print("рецептов:", len(passes(all_tools)), "/60")

print("\n=== каких инструментов не хватает пресетам чаще всего ===")
need = Counter()
for r in recipes:
    for t in set(r.get("tool_ids") or []):
        need[t] += 1
all_preset = set().union(*PRESETS.values())
missing_freq = [(t, n) for t, n in need.most_common() if t not in all_preset]
for t, n in missing_freq[:15]:
    print(f"  {t}: {n} рецептов")
