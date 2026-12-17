from __future__ import annotations

import json
import re
import sqlite3

import httpx

conn = sqlite3.connect("file:.omo/e2e/run2.db?mode=ro", uri=True)
print("версии анкет и планов:")
for row in conn.execute(
    "select w.week_key, w.version, p.id, p.revision, p.state, p.request_version "
    "from week_requests w left join plans p on p.week_request_id=w.id order by w.id, p.id"
):
    print("  ", row)

BASE = "http://127.0.0.1:8012"
with httpx.Client(base_url=BASE, follow_redirects=False) as client:
    for week in ("2031-W07", "2036-06-01-P31"):
        html = client.get(f"/plan?week={week}").text
        if "/replace" not in html:
            print(week, "нет формы замены")
            continue
        token = re.search(r'name="csrf_token" value="([^"]+)"', html).group(1)
        plan_id = re.search(r'name="plan_id" value="(\d+)"', html).group(1)
        version = re.search(r'name="version" value="(\d+)"', html).group(1)
        print(f"\n{week}: plan_id={plan_id} version_формы={version}")
        for label, payload in [
            ("ужин ← завтрачный рецепт #2", {"day": "0", "meal": "uzhin", "recipe_id": "2"}),
            ("завтрак ← обеденный рецепт #21 c порцией 1.75",
             {"day": "0", "meal": "zavtrak", "recipe_id": "21",
              "servings_m0": "1.75", "servings_m1": "1.75"}),
        ]:
            resp = client.post("/replace", data={
                "csrf_token": token, "plan_id": plan_id, "version": version, **payload})
            body = re.sub(r"<[^>]+>", " ", resp.text).replace("\n", " ")
            msg = body.split("Не удалось выполнить действие")[-1].split("К новому расчёту")[0].strip()
            print("  ", label, "=>", resp.status_code, "|", msg[:180] or "(редирект/предпросмотр)")
            print("      Location:", resp.headers.get("location"))
