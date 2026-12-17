"""Диагностика бюджета поиска по последним черновикам accept2/accept3."""
from __future__ import annotations

import json
import sqlite3

for path in (".omo/e2e/accept2.db", ".omo/e2e/accept3.db"):
    conn = sqlite3.connect(f"file:{path}?mode=ro", uri=True)
    print("==", path)
    for week, pid, state, raw in conn.execute(
        "select w.week_key, p.id, p.state, p.snapshot_json from plans p "
        "join week_requests w on p.week_request_id = w.id order by p.id desc limit 6"
    ):
        doc = json.loads(raw)
        prov = doc.get("provenance") or (doc.get("draft") or {}).get("provenance") or {}
        req = doc.get("request_snapshot") or {}
        print(f"  {week} plan={pid} {state} слотов={req.get('slot_count')} "
              f"prov={ {k: prov.get(k) for k in ('budget_search_outcome', 'duration_ms')} }")
