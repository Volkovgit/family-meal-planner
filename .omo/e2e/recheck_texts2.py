"""Recheck: тексты на реальных адресах плана/покупок/кандидатов с данными."""
from __future__ import annotations

import json
import re
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parent))
from playwright.sync_api import sync_playwright  # noqa: E402

OUT = Path(".omo/e2e")
SHOTS = OUT / "shots-recheck"

BAD = {
    "31 дней": r"31\s+дней",
    "из 93 приёма": r"из\s+93\s+приёма",
    "None": r"(?<![\w.-])None(?![\w.-])",
    "порци́и (ударение)": r"порци\u0301и",
    "сырое pcs": r"\bpcs\b",
    "Traceback": r"Traceback|IntegrityError|validation error",
}

CASES = [
    ("http://127.0.0.1:8016", "/plan?week=2030-W04", "plan-2030W04"),
    ("http://127.0.0.1:8016", "/shopping?week=2030-W04", "shopping-2030W04"),
    ("http://127.0.0.1:8016", "/candidates?week=2030-W04", "cand-2030W04"),
    ("http://127.0.0.1:8016", "/plan?week=2030-W03", "plan-2030W03"),
    ("http://127.0.0.1:8016", "/shopping?week=2030-W03", "shopping-2030W03"),
    ("http://127.0.0.1:8017", "/preview?id=5", "tiny-preview31"),
    ("http://127.0.0.1:8017", "/shopping?id=5", "tiny-shopping31"),
    ("http://127.0.0.1:8017", "/plan?week=2030-W05", "tiny-plan31"),
]

rows = []
with sync_playwright() as pw:
    b = pw.chromium.launch()
    ctx = b.new_context(viewport={"width": 1280, "height": 1000}, locale="ru-RU")
    page = ctx.new_page()
    page.set_default_timeout(120000)
    for base, path, label in CASES:
        resp = page.goto(f"{base}{path}", wait_until="networkidle")
        page.wait_for_timeout(250)
        html = page.content()
        main = page.locator("main").inner_text()
        found = {}
        for name, pattern in BAD.items():
            hits = re.findall(rf"(.{{0,70}}{pattern}.{{0,70}})", html)
            if hits:
                found[name] = [h.replace("\n", " ") for h in hits[:4]]
        page.screenshot(path=str(SHOTS / f"texts2-{label}.png"), full_page=True)
        rows.append({"label": label, "url": page.url, "status": resp.status if resp else None,
                     "h1": page.locator("h1").first.inner_text().strip(),
                     "bad": found, "main": main[:1500]})
        print(f"\n[{'OK' if not found else 'ДЕФЕКТ'}] {label} {page.url} [{rows[-1]['status']}] "
              f"h1=<{rows[-1]['h1']}>")
        for name, hits in found.items():
            print(f"   ! {name}: {hits}")
    b.close()

(OUT / "recheck-texts2.json").write_text(json.dumps(rows, ensure_ascii=False, indent=2),
                                        encoding="utf-8")
