"""Считаем: сколько рецептов проходит по инструментам для каждого пресета (только чтение БД)."""
from __future__ import annotations

import json
import sqlite3
import sys

sys.path.insert(0, ".")

DB = ".omo/e2e/e2e.db"

PRESETS = {
    "Базовая кухня": ["stove", "pot", "pan", "knife", "board", "colander"],
    "С духовкой": ["oven", "stove", "pot", "pan", "knife", "board", "baking_dish", "colander", "whisk"],
    "Минимум": ["knife", "board", "pan"],
}

conn = sqlite3.connect(f"file:{DB}?mode=ro", uri=True)
tables = [r[0] for r in conn.execute("select name from sqlite_master where type='table'")]
print("tables:", tables)
print("recipes:", conn.execute("select count(*) from recipes").fetchone())

rows = conn.execute("select id, document_json from recipes").fetchall()
print("recipe rows:", len(rows))
sample = json.loads(rows[0][1])
print("recipe doc keys:", list(sample.keys()))
print("sample:", json.dumps({k: sample[k] for k in list(sample)[:6]}, ensure_ascii=False)[:800])

by_preset: dict[str, dict[str, int]] = {}
for name, tools in PRESETS.items():
    ok = 0
    details = []
    for rid, doc_json in rows:
        doc = json.loads(doc_json)
        required = doc.get("required_tool_ids") or doc.get("tool_ids") or []
        status = doc.get("status")
        missing = [t for t in required if t not in tools]
        if not missing and status in (None, "approved"):
            ok += 1
        else:
            details.append((rid, status, required, missing))
    by_preset[name] = {"ok": ok, "total": len(rows)}
    print(f"\n=== {name}: {ok}/{len(rows)}")
    # сколько исключается именно по инструментам
    excl_tools = [d for d in details if d[3]]
    print(f"    исключено по инструментам: {len(excl_tools)}")
    print(f"    прочие причины (не approved): {len([d for d in details if not d[3]])}")
    if excl_tools[:3]:
        print("    пример:", excl_tools[0])

# какие инструменты вообще требуются рецептами
from collections import Counter  # noqa: E402

need = Counter()
for _rid, doc_json in rows:
    doc = json.loads(doc_json)
    for t in (doc.get("required_tool_ids") or []):
        need[t] += 1
print("\nТребуемые инструменты по рецептам:", dict(need))
print("Итог:", json.dumps(by_preset, ensure_ascii=False))
