"""Recheck: тексты ключевых страниц (/ /plan /shopping /candidates ...) на запрещённые формы."""
from __future__ import annotations

import json
import re
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parent))
from playwright.sync_api import sync_playwright  # noqa: E402

BASE = "http://127.0.0.1:8016"
OUT = Path(".omo/e2e")
SHOTS = OUT / "shots-recheck"

BAD = {
    "31 дней": r"31\s+дней",
    "из 93 приёма": r"из\s+93\s+приёма",
    "None": r"(?<![\w.-])None(?![\w.-])",
    "порци́и (ударение)": r"порци\u0301и",
    "сырое g": r"\d\s*g\b",
    "сырое pcs": r"\bpcs\b",
    "Traceback/англ. ошибки": r"Traceback|IntegrityError|validation error",
}


def scan(page, url: str, label: str) -> dict:
    resp = page.goto(url, wait_until="networkidle")
    page.wait_for_timeout(200)
    html = page.content()
    main = page.locator("main").inner_text()
    found = {}
    for name, pattern in BAD.items():
        hits = re.findall(rf"(.{{0,60}}{pattern}.{{0,60}})", html)
        if hits:
            found[name] = [h.replace("\n", " ") for h in hits[:4]]
    page.screenshot(path=str(SHOTS / f"texts-{len(found)}-{label}.png"), full_page=True)
    return {"label": label, "url": page.url, "status": resp.status if resp else None,
            "h1": page.locator("h1").first.inner_text().strip(),
            "bad": found, "main_head": main[:400]}


def main() -> None:
    rows: list[dict] = []
    with sync_playwright() as pw:
        b = pw.chromium.launch()
        ctx = b.new_context(viewport={"width": 1280, "height": 1000}, locale="ru-RU")
        page = ctx.new_page()
        page.set_default_timeout(120000)
        page.goto(f"{BASE}/", wait_until="networkidle")
        # admin режим, чтобы видеть админские блоки
        page.locator('[data-mode-choice="admin"]').click()
        page.wait_for_timeout(300)
        # найти ссылки на план/покупки
        links = page.locator("nav a, header a, main a").all()
        hrefs = [a.get_attribute("href") for a in links]
        plan = next((h for h in hrefs if h and h.startswith("/plan")), None)
        shop = next((h for h in hrefs if h and h.startswith("/shopping")), None)
        cand = next((h for h in hrefs if h and h.startswith("/candidates")), "/candidates")
        print("links:", plan, shop, cand)
        targets = [("/", "index")]
        if plan:
            targets.append((plan, "plan"))
        else:
            targets.append(("/plan", "plan"))
        if shop:
            targets.append((shop, "shopping"))
        else:
            targets.append(("/shopping", "shopping"))
        targets += [(cand, "candidates"), ("/preview?id=4", "preview4"),
                    ("/setup", "setup"), ("/catalog", "catalog")]
        for path, label in targets:
            rows.append(scan(page, f"{BASE}{path}", label))
        b.close()

    (OUT / "recheck-texts.json").write_text(json.dumps(rows, ensure_ascii=False, indent=2),
                                           encoding="utf-8")
    print("\n===== ТЕКСТЫ =====")
    for row in rows:
        verdict = "OK" if not row["bad"] else "ДЕФЕКТ"
        print(f"\n[{verdict}] {row['label']} {row['url']} [{row['status']}] h1=<{row['h1']}>")
        for name, hits in row["bad"].items():
            print(f"   ! {name}: {hits}")
        if row["bad"]:
            print("   HEAD:", row["main_head"].replace("\n", " | ")[:400])


if __name__ == "__main__":
    main()
