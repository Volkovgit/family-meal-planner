from __future__ import annotations

import re

import httpx

BASE = "http://127.0.0.1:8012"
with httpx.Client(base_url=BASE, follow_redirects=False) as client:
    resp = client.get("/preview?id=42")
    body = re.sub(r"<[^>]+>", " ", resp.text).replace("\n", " ")
    print("GET /preview?id=42:", resp.status_code)
    print("статус:", re.search(r"Меню проверено|Расчёт меню не завершён|Не хватает данных",
                               body).group(0) if re.search(
        r"Меню проверено|Расчёт меню не завершён|Не хватает данных", body) else "?")
    print("причины:", re.findall(r"(рецепт id=\d+ непригоден для слота)", body)[:3])
    print("кнопка принятия:", 'form action="/accept"' in resp.text)
    print("NFC:", [ln for ln in body.split("  ") if "непригоден" in ln][:2])

    resp = client.get("/?week=2032-W05")
    body = re.sub(r"<[^>]+>", " ", resp.text).replace("\n", " ")
    row = [ln for ln in body.splitlines() if "2032-01-26" in ln]
    print("\nстрока истории 2032-W05:", row[:2])
