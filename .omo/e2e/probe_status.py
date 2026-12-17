"""Точные HTTP-статусы для конфликтных POST (без браузера, через httpx venv)."""
from __future__ import annotations

import re

import httpx

BASE = "http://127.0.0.1:8012"
with httpx.Client(base_url=BASE, follow_redirects=False) as client:
    html = client.get("/shopping?week=2031-W07").text
    token = re.search(r'name="csrf_token" value="([^"]+)"', html).group(1)
    plan_id = re.search(r'name="plan_id" value="(\d+)"', html).group(1)
    ing = re.search(r'name="ingredient_id" value="(\d+)"', html).group(1)
    # намеренно устаревшее previous
    resp = client.post("/shopping/check", data={
        "csrf_token": token, "plan_id": plan_id, "ingredient_id": ing,
        "previous": "1", "bought": "on",
    })
    print("POST /shopping/check (устаревшая форма):", resp.status_code)
    print(re.sub(r"<[^>]+>", " ", resp.text).split("Не удалось")[-1][:120].strip())

    # /replace с несовместимым типом
    plan_html = client.get("/plan?week=2031-W07").text
    token = re.search(r'name="csrf_token" value="([^"]+)"', plan_html).group(1)
    pid = re.search(r'name="plan_id" value="(\d+)"', plan_html).group(1)
    version = re.search(r'name="version" value="(\d+)"', plan_html).group(1)
    resp = client.post("/replace", data={
        "csrf_token": token, "plan_id": pid, "version": version,
        "day": "0", "meal": "uzhin", "recipe_id": "2",
    })
    print("\nPOST /replace (завтрачный рецепт в ужин):", resp.status_code)
    body = re.sub(r"<[^>]+>", " ", resp.text).replace("\n", " ")
    print("сообщение:", body.split("Не удалось выполнить действие")[-1].split("К новому расчёту")[0].strip()[:300])

    resp = client.get("/preview?id=14")
    print("\nGET /preview?id=14 (старый черновик):", resp.status_code)
    body = re.sub(r"<[^>]+>", " ", resp.text).replace("\n", " ")
    print("сообщение:", body.split("Не удалось выполнить действие")[-1].split("К новому расчёту")[0].strip()[:200])
