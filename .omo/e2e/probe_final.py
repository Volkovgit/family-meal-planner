from __future__ import annotations

import json
import re
import sqlite3
import urllib.error
import urllib.request

# 1. какой рецепт проходит пресет «Базовая кухня» на полной БД
conn = sqlite3.connect("file:.omo/e2e/run2.db?mode=ro", uri=True)
tools = {"stove", "pot", "pan", "knife", "board", "colander"}
for rid, dj in conn.execute("select id, document_json from recipes"):
    doc = json.loads(dj)
    if not (set(doc.get("tool_ids") or []) - tools):
        print("рецепт, проходящий «Базовую кухню»:", rid, doc["title_ru"], doc.get("tool_ids"))

# 2. статус 409 при конфликте версий /setup
BODY = (
    'csrf_token={csrf}&version=1&member_id=member_x&member_label=Тест&member_kcal=2000'
    '&restrictions_answer=none&tools_answer=none&no_repeat_days=3'
)


def fetch(url: str) -> tuple[int, str]:
    try:
        with urllib.request.urlopen(url) as resp:
            return resp.status, resp.read().decode("utf-8", "replace")
    except urllib.error.HTTPError as exc:
        return exc.code, exc.read().decode("utf-8", "replace")


status, html = fetch("http://127.0.0.1:8012/setup")
token = re.search(r'name="csrf_token" value="([^"]+)"', html).group(1)
data = BODY.format(csrf=token).encode()
req = urllib.request.Request("http://127.0.0.1:8012/setup", data=data, method="POST")
try:
    with urllib.request.urlopen(req) as resp:
        code, text = resp.status, resp.read().decode("utf-8", "replace")
except urllib.error.HTTPError as exc:
    code, text = exc.code, exc.read().decode("utf-8", "replace")
message = re.search(r'<p>(.*?)</p>', re.search(r'notice warn.*', text, re.S).group(0), re.S)
print("POST /setup с устаревшей версией:", code, "|", message.group(1)[:120] if message else "")

# 3. статус 400 /replace с чужим приёмом пищи
status, html = fetch("http://127.0.0.1:8012/plan?week=2035-W06")
token = re.search(r'name="csrf_token" value="([^"]+)"', html).group(1)
plan_id = re.search(r'name="plan_id" value="(\d+)"', html).group(1)
version = re.search(r'name="version" value="(\d+)"', html).group(1)
data = (f"csrf_token={token}&plan_id={plan_id}&version={version}"
        f"&day=0&meal=uzhin&recipe_id=2").encode()
req = urllib.request.Request("http://127.0.0.1:8012/replace", data=data, method="POST")
try:
    with urllib.request.urlopen(req) as resp:
        code, text = resp.status, resp.read().decode("utf-8", "replace")
except urllib.error.HTTPError as exc:
    code, text = exc.code, exc.read().decode("utf-8", "replace")
print("POST /replace (завтрак в ужин):", code)
