"""Recheck: реальные принятые меню/покупки (порт 8018, копия accept2.db)."""
from __future__ import annotations

import json
import re
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parent))
from playwright.sync_api import sync_playwright  # noqa: E402

OUT = Path(".omo/e2e")
SHOTS = OUT / "shots-recheck-accepted"
BASE = "http://127.0.0.1:8018"
BAD = {
    "31 дней": r"31\s+дней",
    "из 93 приёма": r"из\s+93\s+приёма",
    "None": r"(?<![\w.-])None(?![\w.-])",
    "сырое pcs": r"\bpcs\b",
    "сырое g (текст)": r"\b\d+\s*g\b(?!\w)",
    "порци́и": r"порци\u0301и",
    "Traceback": r"Traceback|IntegrityError|validation error",
}
CASES = [("/plan?id=63", "plan-63-31d"), ("/shopping?id=63", "shop-63-31d"),
         ("/plan?id=49", "plan-49-7d"), ("/shopping?id=49", "shop-49-7d"),
         ("/plan?id=4", "plan-4-7d"), ("/shopping?id=4", "shop-4-7d"),
         ("/", "index"), ("/setup", "setup"), ("/candidates?week=2029-03-19-P31", "candidates")]

rows = []
with sync_playwright() as pw:
    b = pw.chromium.launch()
    ctx = b.new_context(viewport={"width": 1280, "height": 1000}, locale="ru-RU")
    page = ctx.new_page()
    page.set_default_timeout(120000)
    for path, label in CASES:
        resp = page.goto(f"{BASE}{path}", wait_until="networkidle")
        page.wait_for_timeout(250)
        html = page.content()
        main = page.locator("main").inner_text()
        # раскрыть порции в меню
        if "/plan" in path:
            for det in page.locator("details").all()[:3]:
                try:
                    det.locator("summary").first.click()
                    page.wait_for_timeout(80)
                except Exception:
                    pass
            main = page.locator("main").inner_text() + "\n" + page.locator("main").inner_text()
        found = {}
        for name, pattern in BAD.items():
            hits = re.findall(rf"(.{{0,60}}{pattern}.{{0,60}})", html)
            if hits:
                found[name] = [h.replace("\n", " ") for h in hits[:3]]
        h1 = page.locator("h1").first.inner_text().strip()
        page.screenshot(path=str(SHOTS / f"{label}.png"), full_page=True)
        print(f"\n[{'OK' if not found else 'ДЕФЕКТ'}] {label} -> {page.url} "
              f"[{resp.status if resp else '?'}] h1=<{h1}>")
        for name, hits in found.items():
            print("   !", name, hits)
        print("   head:", " | ".join(main.splitlines()[:6])[:300])
        rows.append({"label": label, "url": page.url, "h1": h1,
                     "status": resp.status if resp else None, "bad": found, "main": main[:2500]})
    b.close()

(OUT / "recheck-accepted.json").write_text(json.dumps(rows, ensure_ascii=False, indent=2),
                                         encoding="utf-8")
