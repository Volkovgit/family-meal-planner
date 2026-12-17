"""Быстрая проверка переключателя режима и видимости секций."""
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
    print("before:", page.get_attribute("html", "data-mode"),
          "| cookies:", [c["name"] for c in ctx.cookies()])
    page.locator('[data-mode-choice="admin"]').click()
    page.wait_for_timeout(200)
    print("after click:", page.get_attribute("html", "data-mode"),
          "| cookies:", [(c["name"], c["value"][:12], c.get("sameSite")) for c in ctx.cookies()])
    page.goto(f"{BASE}/catalog", wait_until="networkidle")
    print("catalog html mode:", page.get_attribute("html", "data-mode"))
    for sel in (".user-only h1", ".admin-only h1", "h1"):
        loc = page.locator(sel)
        print(sel, "count", loc.count(), "visible", loc.first.is_visible() if loc.count() else None,
              "text", (loc.first.inner_text() if loc.count() else None))
    page.goto(f"{BASE}/stores", wait_until="networkidle")
    print("stores html mode:", page.get_attribute("html", "data-mode"),
          "| admin form visible:", page.locator('button:has-text("Найти через MCP")').is_visible())
    browser.close()
