"""Recheck R2: конфиг реально влияет на бюджет планировщика (маленький лимит → быстрый таймаут)."""
from __future__ import annotations

import json
import re
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parent))
from playwright.sync_api import sync_playwright  # noqa: E402

BASE = "http://127.0.0.1:8017"
OUT = Path(".omo/e2e")
SHOTS = OUT / "shots-recheck-tiny"
SHOTS.mkdir(parents=True, exist_ok=True)
WEEK = "2030-W03"
START = "2030-01-14"


def generate_week(page) -> dict:
    page.goto(f"{BASE}/?week={WEEK}", wait_until="networkidle")
    page.locator('#new-calculation button[type="submit"]').click()
    page.wait_for_load_state("networkidle")
    # шаг 1 → 2
    page.click('button[name="action"][value="next"]')
    page.wait_for_load_state("networkidle")
    # шаг 2 → 3
    page.click('button[name="action"][value="next"]')
    page.wait_for_load_state("networkidle")
    page.fill('[name="start_date"]', START)
    page.select_option('[name="duration_days"]', "7")
    started = time.monotonic()
    page.click('button[name="action"][value="generate"]')
    page.wait_for_load_state("networkidle", timeout=600000)
    elapsed = round(time.monotonic() - started, 2)
    page.wait_for_timeout(300)
    main = page.locator("main").inner_text()
    return {
        "url": page.url,
        "elapsed_s": elapsed,
        "h1": page.locator("h1").first.inner_text().strip(),
        "status_line": page.locator("p.status").first.inner_text().strip()
        if page.locator("p.status").count() else "",
        "notice_h2": page.locator("section.notice h2").first.inner_text().strip()
        if page.locator("section.notice h2").count() else "",
        "has_retry": page.locator('button:has-text("Повторить расчёт")').count() > 0,
        "has_accept": page.locator('form[action="/accept"] button').count() > 0,
        "main": main[:2500],
    }


with sync_playwright() as pw:
    b = pw.chromium.launch()
    ctx = b.new_context(viewport={"width": 1280, "height": 1000}, locale="ru-RU")
    page = ctx.new_page()
    page.set_default_timeout(120000)
    data = generate_week(page)
    page.screenshot(path=str(SHOTS / "r2-timeout.png"), full_page=True)
    checks = {
        "fast": data["elapsed_s"] <= 5.0,
        "timed_out_screen": "Расчёт прерван по времени" in data["notice_h2"],
        "count_phrase": bool(re.search(r"собрано \d+ из 21 приёма", data["notice_h2"])),
        "retry": data["has_retry"],
        "no_accept": not data["has_accept"],
        "no_31_days": "31 дней" not in data["main"],
        "no_93": "93 приём" not in data["main"],
        "no_none": not re.search(r"(?<![\w.-])None(?![\w.-])", page.content()),
    }
    print(json.dumps({k: data[k] for k in ("url", "elapsed_s", "h1", "status_line", "notice_h2",
                                           "has_retry", "has_accept")}, ensure_ascii=False, indent=2))
    print("\nCHECKS:", json.dumps(checks, ensure_ascii=False))
    print("\nMAIN:\n", data["main"])
    (OUT / "recheck-r2-tiny.json").write_text(
        json.dumps({"data": data, "checks": checks}, ensure_ascii=False, indent=2), encoding="utf-8")
    b.close()
