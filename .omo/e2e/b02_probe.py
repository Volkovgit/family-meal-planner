"""Разбор черновиков 2027-W32/W33: какие слоты пустые и почему."""
from __future__ import annotations

import json
import sqlite3
from decimal import Decimal

conn = sqlite3.connect("file:.omo/e2e/accept2.db?mode=ro", uri=True)
profile = json.loads(conn.execute("select document_json from family_profile").fetchone()[0])
print("профиль:", [(m.get("label"), m.get("kcal_target")) for m in profile.get("members", [])],
      "no_repeat", profile.get("no_repeat_days"),
      "tools", len(profile.get("available_tool_ids") or []), sorted(profile.get("available_tool_ids") or []))

for week in ("2027-W32", "2027-W33"):
    row = conn.execute(
        "select p.id, p.snapshot_json, p.state from plans p join week_requests w "
        "on p.week_request_id = w.id where w.week_key = ? order by p.revision desc limit 1", (week,)
    ).fetchone()
    doc = json.loads(row[1])
    request = doc.get("request_snapshot") or {}
    draft = doc.get("draft") if "draft" in doc else doc
    entries = draft.get("entries") or doc.get("entries") or []
    filled = [e for e in entries if e.get("recipe_id")]
    print("==", week, "plan", row[0], row[2], "слотов:", len(entries), "заполнено:", len(filled))
    print("   request tools:", len(request.get("available_tool_ids") or []))
    print("   рецепты:", sorted({e["recipe_id"] for e in filled}))
    # рецепты доступности
    ids = sorted({e["recipe_id"] for e in filled})
    kcal = {}
    for rid in ids:
        r = conn.execute("select document_json from recipes where id=?", (rid,)).fetchone()
        if r is None:
            continue
        rdoc = json.loads(r[0])
        kcal[rid] = (rdoc.get("title_ru"), (rdoc.get("nutrition") or {}).get("per_portion", {}).get("kcal"),
                     rdoc.get("meals"))
    for rid, info in kcal.items():
        print("     ", rid, info)
