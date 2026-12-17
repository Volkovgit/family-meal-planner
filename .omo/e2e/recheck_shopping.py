"""Recheck: покупки по принятому плану + порции на странице меню."""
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
BAD = {"31 дней": r"31\s+дней", "None": r"(?<![\w.-])None(?![\w.-])",
       "сырое pcs": r"\bpcs\b", "голое g/": r"\d+\s*g/", "порци́и": r"порци\u0301и"}

with sync_playwright() as pw:
    b = pw.chromium.launch()
    ctx = b.new_context(viewport={"width": 1280, "height": 1000}, locale="ru-RU")
    page = ctx.new_page()
    page.set_default_timeout(120000)
    page.goto(f"{BASE}/", wait_until="networkidle")
    html = page.content()
    links = sorted({m for m in re.findall(r'href="([^"]*(?:plan|shopping|preview)[^"]*)"', html)})
    print("links on /:", links)
    # из истории: все /preview?id=N и /shopping?id=N встречаются, проверим 1..8
    rows = []
    for pid in range(1, 10):
        r = page.goto(f"{BASE}/shopping?id={pid}", wait_until="networkidle")
        page.wait_for_timeout(120)
        main = page.locator("main").inner_text()
        if "Нет принятого меню" in main or "Страница не найдена" in main:
            print(f"  shopping id={pid}: redirect/404 -> {page.url} {main.splitlines()[:2]}")
            continue
        status = r.status if r else None
        found = {}
        page_html = page.content()
        for name, pattern in BAD.items():
            hits = re.findall(rf"(.{{0,70}}{pattern}.{{0,70}})", page_html)
            if hits:
                found[name] = [h.replace("\n", " ") for h in hits[:3]]
        page.screenshot(path=str(SHOTS / f"shopping-{pid}.png"), full_page=True)
        print(f"\n[{'OK' if not found else 'ДЕФЕКТ'}] shopping id={pid} [{status}] {page.url} "
              f"h1=<{page.locator('h1').first.inner_text().strip()}>")
        for name, hits in found.items():
            print("   !", name, hits)
        rows.append({"id": pid, "url": page.url, "status": status, "bad": found,
                     "h1": page.locator("h1").first.inner_text().strip(),
                     "main": main[:1500]})
        if rows:
            break
    # страница меню: порции
    page.goto(f"{BASE}/preview?id=4", wait_until="networkidle")
    page.locator("main").inner_text()
    for det in page.locator("details").all()[:2]:
        try:
            det.locator("summary").first.click()
            page.wait_for_timeout(150)
        except Exception:
            pass
    main = page.locator("main").inner_text()
    print("\n=== preview 4 (раскрытые порции) ===")
    print(main[:2500])
    page.screenshot(path=str(SHOTS / "preview4-open.png"), full_page=True)
    b.close()

(OUT / "recheck-shopping.json").write_text(json.dumps(rows, ensure_ascii=False, indent=2),
                                          encoding="utf-8")
