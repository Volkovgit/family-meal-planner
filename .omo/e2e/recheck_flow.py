"""Recheck: найти принятые планы и проверить /plan + /shopping на тексты."""
from __future__ import annotations

import json
import re
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parent))
from playwright.sync_api import sync_playwright  # noqa: E402

OUT = Path(".omo/e2e")
SHOTS = OUT / "shots-recheck"
BASE = "http://127.0.0.1:8016"
BAD = {"31 дней": r"31\s+дней", "из 93 приёма": r"из\s+93\s+приёма",
       "None": r"(?<![\w.-])None(?![\w.-])", "сырое pcs": r"\bpcs\b",
       "порци́и": r"порци\u0301и"}


def scan(page, path: str, label: str) -> dict:
    resp = page.goto(f"{BASE}{path}", wait_until="networkidle")
    page.wait_for_timeout(200)
    html = page.content()
    main = page.locator("main").inner_text()
    found = {}
    for name, pattern in BAD.items():
        hits = re.findall(rf"(.{{0,70}}{pattern}.{{0,70}})", html)
        if hits:
            found[name] = [h.replace("\n", " ") for h in hits[:3]]
    h1 = page.locator("h1").first.inner_text().strip()
    page.screenshot(path=str(SHOTS / f"flow-{label}.png"), full_page=True)
    print(f"\n[{'OK' if not found else 'ДЕФЕКТ'}] {label} {page.url} [{resp.status if resp else '?'}] "
          f"h1=<{h1}>")
    for name, hits in found.items():
        print("   !", name, hits)
    return {"label": label, "path": path, "url": page.url, "h1": h1,
            "status": resp.status if resp else None, "bad": found, "main": main[:1800]}


rows: list[dict] = []
with sync_playwright() as pw:
    b = pw.chromium.launch()
    ctx = b.new_context(viewport={"width": 1280, "height": 1000}, locale="ru-RU")
    page = ctx.new_page()
    page.set_default_timeout(120000)
    for pid in range(1, 8):
        page.goto(f"{BASE}/preview?id={pid}", wait_until="networkidle")
        main = page.locator("main").inner_text()
        has_accept = page.locator('form[action="/accept"] button').count() > 0
        head = main.splitlines()[:6]
        print(f"preview {pid}: h1=<{page.locator('h1').first.inner_text().strip()}> "
              f"accept={has_accept} | {' / '.join(head)[:160]}")
        if not has_accept:
            continue
        rows.append(scan(page, f"/shopping?id={pid}", f"shopping-{pid}"))
        # нажать «Принять меню» из preview, если есть
        with page.expect_navigation(wait_until="networkidle"):
            page.locator('form[action="/accept"] button').first.click()
        rows.append(scan(page, f"/plan?week=2030-W04", "plan-after-accept"))
        rows.append(scan(page, f"/shopping?week=2030-W04", "shopping-after-accept"))
        break
    b.close()

(OUT / "recheck-flow.json").write_text(json.dumps(rows, ensure_ascii=False, indent=2),
                                     encoding="utf-8")
