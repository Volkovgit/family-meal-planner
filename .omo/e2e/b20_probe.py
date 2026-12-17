"""Принятые планы в accept2.db: id, неделя, длительность, участники."""
from __future__ import annotations

import json
import sqlite3

conn = sqlite3.connect("file:.omo/e2e/accept2.db?mode=ro", uri=True)
for pid, state, week, raw in conn.execute(
    "select p.id, p.state, w.week_key, p.snapshot_json from plans p "
    "join week_requests w on p.week_request_id = w.id where p.state='accepted' order by p.id"
):
    doc = json.loads(raw)
    req = doc.get("request_snapshot") or {}
    members = [(m.get("label"), m.get("kcal_target")) for m in req.get("members", [])]
    print(pid, state, week, req.get("duration_days"), members)
