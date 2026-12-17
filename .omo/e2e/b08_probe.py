"""Проверка: не сохранились ли записи с пустыми именами после наших тестов."""
from __future__ import annotations

import json
import sqlite3

conn = sqlite3.connect("file:.omo/e2e/accept2.db?mode=ro", uri=True)
for table in ("ingredients", "recipes", "tools"):
    for rid, name, raw in conn.execute(f"select id, name, document_json from {table}"):
        if not (name or "").strip() or not json.loads(raw).get("name", json.loads(raw).get("title_ru", "x")):
            print(table, rid, repr(name), (raw or "")[:160])
