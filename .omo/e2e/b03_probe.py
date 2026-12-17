"""Разбор последних планов 2029-W13."""
from __future__ import annotations

import json
import sqlite3

conn = sqlite3.connect("file:.omo/e2e/accept2.db?mode=ro", uri=True)
profile = json.loads(conn.execute("select document_json from family_profile").fetchone()[0])
print("профиль:", [(m.get("label"), m.get("kcal_target")) for m in profile.get("members", [])],
      "no_repeat", profile.get("no_repeat_days"),
      "equipment", sorted(profile.get("available_tool_ids") or []))
for week, pid, state, raw in conn.execute(
    "select w.week_key, p.id, p.state, p.snapshot_json from plans p "
    "join week_requests w on p.week_request_id = w.id "
    "where w.week_key like '2029-W1%' order by p.id"
):
    doc = json.loads(raw)
    req = doc.get("request_snapshot") or {}
    issues = doc.get("issues") or (doc.get("draft") or {}).get("issues") or []
    print("==", week, pid, state, [(m.get("label"), m.get("kcal_target")) for m in req.get("members", [])],
          "no_repeat", req.get("no_repeat_days"), "tools", len(req.get("available_tool_ids") or []))
    for issue in issues[:6]:
        print("   *", issue)
    entries = (doc.get("draft") or doc).get("entries") or []
    print("   слотов:", len(entries), "заполнено:", len([e for e in entries if e.get("recipe_id")]))
