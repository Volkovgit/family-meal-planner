"""Печать записанного сценария: python .omo/e2e/adump.py <name> [body_chars]."""
from __future__ import annotations

import json
import sys
from pathlib import Path

name = sys.argv[1]
limit = int(sys.argv[2]) if len(sys.argv) > 2 else 1200
data = json.loads((Path(".omo/e2e/acc") / f"{name}.json").read_text(encoding="utf-8"))
out: list[str] = []
for key, value in data.get("checks", {}).items():
    out.append(f"[{'OK' if value['ok'] else 'ДЕФЕКТ'}] {key}: {value['detail']}")
for event in data["events"]:
    out.append(f"\n#### {event.get('label')} [{event.get('status')}] {event.get('url')}")
    if event.get("h1"):
        out.append(f"   H1: {event['h1']}")
    if event.get("note"):
        out.append(f"   note: {event['note']}")
    if event.get("error"):
        out.append(f"   ERROR: {event['error'][:1500]}")
    body = (event.get("body") or "").replace("\n", " | ")
    if body:
        out.append(f"   BODY: {body[:limit]}")
if data.get("console"):
    out.append("\nCONSOLE: " + json.dumps(data["console"], ensure_ascii=False))
if data.get("failed"):
    out.append("\nHTTP: " + json.dumps(data["failed"], ensure_ascii=False))
text = "\n".join(out)
Path(f".omo/e2e/acc/{name}.txt").write_text(text, encoding="utf-8")
print(text[:200000])
