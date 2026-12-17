"""Сделать accept2.db чистым стендом: 1 участник, 38+ инструментов, no_repeat 3 —
как было в e2e.db, чтобы сценарии были сопоставимы.

Профиль правится напрямую в копии стенда (не в рабочей базе).
"""
from __future__ import annotations

import json
import sqlite3
from decimal import Decimal

path = ".omo/e2e/accept2.db"
conn = sqlite3.connect(path)
row = conn.execute("select id, document_json from family_profile").fetchone()
doc = json.loads(row[1])
print("было:", [(m.get("label"), m.get("kcal_target")) for m in doc.get("members", [])],
      len(doc.get("available_tool_ids") or []))
doc["members"] = [{"id": "member_masha", "label": "Маша", "kcal_target": "2000"}]
tools = [r[0] for r in conn.execute("select id from tools")]
doc["available_tool_ids"] = sorted(tools)
doc["no_repeat_days"] = 3
conn.execute("update family_profile set document_json=? where id=?",
             (json.dumps(doc, ensure_ascii=False), row[0]))
conn.commit()
doc2 = json.loads(conn.execute("select document_json from family_profile").fetchone()[0])
print("стало:", [(m.get("label"), m.get("kcal_target")) for m in doc2.get("members", [])],
      len(doc2.get("available_tool_ids") or []), "no_repeat", doc2.get("no_repeat_days"))
print("Decimal check:", Decimal(doc2["members"][0]["kcal_target"]))
conn.close()
