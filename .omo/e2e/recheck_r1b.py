"""Recheck R1b: точные HTTP-статусы 400/409 на страницах ошибок."""
from __future__ import annotations

import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parent))
from playwright.sync_api import sync_playwright  # noqa: E402

BASE = "http://127.0.0.1:8016"
BAD = ('{"schema_version": 1, "id": 0, "name": "", "unit": "g", "department": "",'
       ' "aliases": [], "allergens": [], "composition_reviewed": false,'
       ' "purchase_policy": {"kind": "buy", "reason": null}, "nutrition_per_100g": null,'
       ' "density_g_per_ml": null, "grams_per_piece": null, "source_notes": null}')

with sync_playwright() as pw:
    b = pw.chromium.launch()
    ctx = b.new_context(locale="ru-RU")
    page = ctx.new_page()
    page.set_default_timeout(60000)
    docs: list[tuple[str, int]] = []
    page.on("response", lambda r: docs.append((r.url, r.status))
            if r.request.resource_type == "document" else None)

    page.goto(f"{BASE}/catalog", wait_until="networkidle")
    page.locator('[data-mode-choice="admin"]').click()
    page.wait_for_timeout(200)
    add = page.locator("details").filter(has=page.locator("summary:text-is('Добавить: Ингредиенты')"))
    if add.count() and not add.first.get_attribute("open"):
        add.first.locator("summary").first.click()
        page.wait_for_timeout(100)
    form = page.locator(
        'details:has(summary:text-is("Добавить: Ингредиенты")) form[action="/catalog/ingredient"]')
    form.locator('textarea[name="document"]').fill(BAD)
    with page.expect_navigation(wait_until="networkidle"):
        form.locator('button[value="save"]').click()
    print("400 =>", [d for d in docs if "catalog/ingredient" in d[0]], "h1:",
          page.locator("h1").first.inner_text().strip(), "| title:", page.title())

    # 409 через устаревшую версию анкеты периода
    second = ctx.new_page()
    second.set_default_timeout(60000)
    second.goto(f"{BASE}/setup", wait_until="networkidle")
    third = ctx.new_page()
    third.set_default_timeout(60000)
    third.goto(f"{BASE}/setup", wait_until="networkidle")
    second.locator('form[action="/setup"] .actions button:has-text("Сохранить семью")').click()
    second.wait_for_load_state("networkidle")
    second_h1 = second.locator("h1").first.inner_text().strip()
    seen: list[tuple[str, int]] = []
    third.on("response", lambda r: seen.append((r.url, r.status))
             if r.request.resource_type == "document" else None)
    third.locator('form[action="/setup"] .actions button:has-text("Сохранить семью")').click()
    third.wait_for_load_state("networkidle")
    print("409 =>", seen, "h1:", third.locator("h1").first.inner_text().strip(),
          "| title:", third.title(), "| первая вкладка:", second_h1)
    # 404
    resp = page.goto(f"{BASE}/nope", wait_until="networkidle")
    print("404 =>", resp.status, "h1:", page.locator("h1").first.inner_text().strip())
    b.close()
