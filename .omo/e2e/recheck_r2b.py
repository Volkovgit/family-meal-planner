"""Recheck R2b: отказной экран 31 день (маленький бюджет) и нормальная генерация 7 дней."""
from __future__ import annotations

import json
import re
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parent))
from playwright.sync_api import sync_playwright  # noqa: E402

OUT = Path(".omo/e2e")


def generate(page, base: str, week: str, start: str, duration: int) -> dict:
    page.goto(f"{base}/?week={week}", wait_until="networkidle")
    page.locator('#new-calculation button[type="submit"]').click()
    page.wait_for_load_state("networkidle")
    page.click('button[name="action"][value="next"]')
    page.wait_for_load_state("networkidle")
    page.click('button[name="action"][value="next"]')
    page.wait_for_load_state("networkidle")
    page.fill('[name="start_date"]', start)
    page.select_option('[name="duration_days"]', str(duration))
    started = time.monotonic()
    page.click('button[name="action"][value="generate"]')
    page.wait_for_load_state("networkidle", timeout=1200000)
    elapsed = round(time.monotonic() - started, 2)
    page.wait_for_timeout(300)
    html = page.content()
    main = page.locator("main").inner_text()
    return {
        "url": page.url, "elapsed_s": elapsed,
        "h1": page.locator("h1").first.inner_text().strip(),
        "notice_h2": page.locator("section.notice h2").first.inner_text().strip()
        if page.locator("section.notice h2").count() else "",
        "h2_all": page.locator("h2").all_inner_texts(),
        "has_retry": page.locator('button:has-text("Повторить расчёт")').count() > 0,
        "has_accept": page.locator('form[action="/accept"] button').count() > 0,
        "bad_31_days": "31 дней" in html,
        "bad_93_priema": "93 приёма" in html,
        "bad_iz_priema": bool(re.search(r"из приёма", html)),
        "html_none": bool(re.search(r"(?<![\w.-])None(?![\w.-])", html)),
        "main": main[:2500],
    }


out: dict = {}
with sync_playwright() as pw:
    b = pw.chromium.launch()
    ctx = b.new_context(viewport={"width": 1280, "height": 1000}, locale="ru-RU")
    page = ctx.new_page()
    page.set_default_timeout(180000)
    # 1) 31 день при крошечном бюджете: отказной экран и склонения
    out["tiny31"] = generate(page, "http://127.0.0.1:8017", "2030-W05", "2030-01-28", 31)
    page.screenshot(path=str(OUT / "shots-recheck-tiny" / "r2-tiny31.png"), full_page=True)
    # 2) обычный конфиг (8016): 7 дней должен собраться
    out["normal7"] = generate(page, "http://127.0.0.1:8016", "2030-W04", "2030-01-21", 7)
    page.screenshot(path=str(OUT / "shots-recheck" / "r2-normal7.png"), full_page=True)
    b.close()

print(json.dumps({k: {kk: v[kk] for kk in ("url", "elapsed_s", "h1", "notice_h2", "has_retry",
                                           "has_accept", "bad_31_days", "bad_93_priema",
                                           "bad_iz_priema", "html_none")}
                  for k, v in out.items()}, ensure_ascii=False, indent=2))
print("\n== tiny31 h2:", out["tiny31"]["h2_all"])
print("\n== tiny31 MAIN:\n", out["tiny31"]["main"])
print("\n== normal7 h2:", out["normal7"]["h2_all"])
print("\n== normal7 MAIN:\n", out["normal7"]["main"][:1800])
(OUT / "recheck-r2b.json").write_text(json.dumps(out, ensure_ascii=False, indent=2), encoding="utf-8")
