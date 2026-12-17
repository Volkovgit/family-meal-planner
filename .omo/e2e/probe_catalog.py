"""Проверка каталога: разметка и режим."""
from __future__ import annotations

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parent))
from harness import BASE
from playwright.sync_api import sync_playwright

with sync_playwright() as pw:
    browser = pw.chromium.launch()
    ctx = browser.new_context(viewport={"width": 1280, "height": 900})
    page = ctx.new_page()
    page.goto(f"{BASE}/", wait_until="networkidle")
    page.locator('[data-mode-choice="admin"]').click()
    page.goto(f"{BASE}/catalog", wait_until="networkidle")
    print("mode:", page.get_attribute("html", "data-mode"))
    print("summaries:", page.locator("summary").all_inner_texts()[:12])
    loc = page.locator('details:has(> summary:has-text("Добавить: Ингредиенты"))')
    print("details with direct summary:", loc.count())
    loc2 = page.locator('details:has(summary:has-text("Добавить: Ингредиенты"))')
    print("details any summary:", loc2.count(), "visible:", loc2.first.is_visible() if loc2.count() else None)
    if loc2.count():
        loc2.first.locator("> summary").click()
        print("after click open:", loc2.first.get_attribute("open"))
    browser.close()
