from __future__ import annotations

import re

import httpx

BASE = "http://127.0.0.1:8012"
with httpx.Client(base_url=BASE, follow_redirects=False) as client:
    # --- 409 на /setup (устаревшая версия профиля)
    html = client.get("/setup").text
    token = re.search(r'name="csrf_token" value="([^"]+)"', html).group(1)
    version = re.search(r'name="version" value="(\d+)"', html).group(1)
    old = str(int(version) - 1)
    resp = client.post("/setup", data={
        "csrf_token": token, "version": old, "member_id": "m1", "member_label": "Тест",
        "member_kcal": "2000", "restrictions_answer": "none", "tools_answer": "none",
        "no_repeat_days": "3",
    })
    body = re.sub(r"<[^>]+>", " ", resp.text).replace("\n", " ")
    print("POST /setup (версия -1):", resp.status_code, "|",
          body.split("Не удалось выполнить действие")[-1].split("К новому расчёту")[0].strip()[:160])

    # --- 400 /replace с чужим приёмом пищи
    html = client.get("/plan?week=2035-W06").text
    token = re.search(r'name="csrf_token" value="([^"]+)"', html).group(1)
    plan_id = re.search(r'name="plan_id" value="(\d+)"', html).group(1)
    version = re.search(r'name="version" value="(\d+)"', html).group(1)
    resp = client.post("/replace", data={
        "csrf_token": token, "plan_id": plan_id, "version": version,
        "day": "0", "meal": "uzhin", "recipe_id": "2",
    })
    body = re.sub(r"<[^>]+>", " ", resp.text).replace("\n", " ")
    print("POST /replace (завтрачный рецепт в ужин):", resp.status_code, "|",
          body.split("Не удалось выполнить действие")[-1].split("К новому расчёту")[0].strip()[:200])

    # --- 400 /replace с порцией вне правил
    resp = client.post("/replace", data={
        "csrf_token": token, "plan_id": plan_id, "version": version,
        "day": "0", "meal": "zavtrak", "recipe_id": "21",
        "servings_m0": "1.75", "servings_m1": "1.75",
    })
    body = re.sub(r"<[^>]+>", " ", resp.text).replace("\n", " ")
    print("POST /replace (порция вне правил):", resp.status_code, "|",
          body.split("Не удалось выполнить действие")[-1].split("К новому расчёту")[0].strip()[:200])
