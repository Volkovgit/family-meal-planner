"""Recheck: /plan и /shopping для периодов из истории."""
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

WEEKS = ["2029-03-01-P31", "2029-W18", "2030-W04", "2026-W49"]
rows = []
with sync_playwright() as pw:
    b = pw.chromium.launch()
    ctx = b.new_context(viewport={"width": 1280, "height": 1000}, locale="ru-RU")
    page = ctx.new_page()
    page.set_default_timeout(120000)
    for week in WEEKS:
        for kind in ("plan", "shopping"):
            path = f"/{kind}?week={week}"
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
            label = f"{kind}-{week}"
            page.screenshot(path=str(SHOTS / f"flow2-{label}.png"), full_page=True)
            print(f"\n[{'OK' if not found else 'ДЕФЕКТ'}] {label} -> {page.url} "
                  f"[{resp.status if resp else '?'}] h1=<{h1}>")
            for name, hits in found.items():
                print("   !", name, hits)
            print("   head:", " | ".join(main.splitlines()[:8])[:320])
            rows.append({"label": label, "url": page.url, "h1": h1,
                         "status": resp.status if resp else None, "bad": found,
                         "main": main[:2000]})
    b.close()

(OUT / "recheck-flow2.json").write_text(json.dumps(rows, ensure_ascii=False, indent=2),
                                       encoding="utf-8")
