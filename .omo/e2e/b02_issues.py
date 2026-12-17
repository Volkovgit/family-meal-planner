"""Причины неудачи 31 дня."""
from __future__ import annotations

import json
import sqlite3

conn = sqlite3.connect("file:.omo/e2e/accept2.db?mode=ro", uri=True)
rows = conn.execute(
    "select w.week_key, p.id, p.state, p.snapshot_json, p.created_at from plans p "
    "join week_requests w on p.week_request_id = w.id where w.week_key like '2029%' order by p.id"
).fetchall()
for week, pid, state, raw, created in rows:
    doc = json.loads(raw)
    request = doc.get("request_snapshot") or {}
    print("==", week, pid, state, created,
          [(m.get("label"), m.get("kcal_target")) for m in request.get("members", [])],
          "no_repeat", request.get("no_repeat_days"),
          "tools", len(request.get("available_tool_ids") or []))
    issues = doc.get("issues") or (doc.get("draft") or {}).get("issues") or []
    for issue in issues[:6]:
        print("   *", issue)
    prov = doc.get("provenance") or (doc.get("draft") or {}).get("provenance") or {}
    print("   prov:", {k: prov.get(k) for k in
                       ("budget_search_outcome", "elapsed_s", "timed_out", "slots_filled") if k in prov})
