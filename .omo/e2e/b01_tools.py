"""Разбор: почему «Минимум» даёт мало рецептов; какие tool_ids в рецептах."""
from __future__ import annotations

import json
import sqlite3
from collections import Counter

conn = sqlite3.connect("file:.omo/e2e/accept2.db?mode=ro", uri=True)
base = {"pan", "stove"}
tool_sets = Counter()
approved = 0
for rid, raw in conn.execute("select id, document_json from recipes"):
    doc = json.loads(raw)
    if doc.get("status") != "approved":
        continue
    approved += 1
    tools = set(doc.get("tool_ids") or [])
    if not (tools - base):
        tool_sets[tuple(sorted(tools))] += 1
print("approved:", approved)
print("рецептов, которым хватает только pan/stove:", sum(tool_sets.values()))
for key, count in tool_sets.most_common(10):
    print("  ", key, count)
all_tools = Counter()
for rid, raw in conn.execute("select id, document_json from recipes"):
    doc = json.loads(raw)
    if doc.get("status") != "approved":
        continue
    for tool in doc.get("tool_ids") or []:
        all_tools[tool] += 1
print("частые tool_ids:", all_tools.most_common(20))
