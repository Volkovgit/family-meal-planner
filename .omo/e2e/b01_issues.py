"""Точные причины неудачи «Минимум» из сохранённых черновиков."""
from __future__ import annotations

import json
import sqlite3

conn = sqlite3.connect("file:.omo/e2e/accept2.db?mode=ro", uri=True)
rows = conn.execute(
    "select w.week_key, p.id, p.state, p.snapshot_json from plans p "
    "join week_requests w on p.week_request_id = w.id "
    "where w.week_key like '2027-W3%' order by p.id"
).fetchall()
for week, pid, state, raw in rows:
    doc = json.loads(raw)
    request = doc.get("request_snapshot") or {}
    members = [(m.get("label"), m.get("kcal_target")) for m in request.get("members", [])]
    issues = doc.get("issues") if isinstance(doc.get("issues"), list) else None
    if issues is None:
        draft = doc.get("draft") or {}
        issues = draft.get("issues")
    provenance = doc.get("provenance") or (doc.get("draft") or {}).get("provenance")
    print(f"== {week} plan={pid} {state} members={members} no_repeat={request.get('no_repeat_days')}")
    for issue in (issues or [])[:8]:
        print("   *", issue)
    if provenance:
        print("   provenance:", {k: provenance.get(k) for k in
                                ("budget_search_outcome", "elapsed_s", "timed_out") if k in provenance})
