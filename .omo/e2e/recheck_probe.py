"""Probe: что в e2e.db (профиль, недели) на сервере 8017."""
from __future__ import annotations

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parent))
from playwright.sync_api import sync_playwright  # noqa: E402

BASE = "http://127.0.0.1:8017"

with sync_playwright() as pw:
    b = pw.chromium.launch()
    p = b.new_context(locale="ru-RU").new_page()
    p.set_default_timeout(60000)
    r = p.goto(f"{BASE}/", wait_until="networkidle")
    print("home", r.status, p.locator("h1").first.inner_text().strip())
    print(p.locator("main").inner_text()[:1500])
    print("\n--- /setup")
    p.goto(f"{BASE}/setup", wait_until="networkidle")
    rows = p.locator(".member-row")
    print("members:", rows.count())
    for i in range(rows.count()):
        print("  ", rows.nth(i).locator('[name="member_label"]').input_value(),
              rows.nth(i).locator('[name="member_kcal"]').input_value())
    print("version:", p.locator('input[name="version"]').first.input_value()
          if p.locator('input[name="version"]').count() else "<none>")
    b.close()
