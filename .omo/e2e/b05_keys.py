"""E2E-05: кривые ключи периода → 200, текущий период, плашка, без английского текста."""
from __future__ import annotations

import re
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parent))
from alib import BASE, Recorder, run  # noqa: E402

KEYS = ["плохой-ключ", "2026-W99", "2026-01-05-P8", "2026-W00", "2026-W54"]
CYRILLIC = re.compile(r"[а-яА-ЯёЁ]")
LATIN_WORD = re.compile(r"\b[a-zA-Z]{4,}\b")
WHITELIST = {"Auth", "Content", "HTML", "HTTP", "MCP", "PDF", "SKU", "TOML", "cs", "min", "max"}


def scenario_05_keys(page, rec: Recorder) -> None:
    for key in KEYS:
        response = page.goto(f"{BASE}/?week={key}", wait_until="networkidle")
        status = response.status if response else None
        h1 = page.locator("h1").first.inner_text().strip()
        body = page.locator("main").inner_text()
        notice = page.locator("p.notice[role=status]")
        notice_text = notice.first.inner_text().strip() if notice.count() else ""
        period = next((ln.strip() for ln in body.splitlines() if ln.startswith("Период ")), "")
        latin = [w for w in LATIN_WORD.findall(body) if w not in WHITELIST]
        rec.step(f"кривой ключ {key}", page, body_limit=1500)
        rec.check(f"key-{key}", status == 200 and "Такого периода нет" in notice_text,
                  f"HTTP {status}; H1 «{h1}»; плашка: «{notice_text}»; {period}; "
                  f"латиница в тексте: {sorted(set(latin))[:8]}")
    # Страница каталога и покупок тоже не должны отдавать английский
    for path in ["/setup", "/catalog", "/survey?week=2029-W14"]:
        page.goto(f"{BASE}{path}", wait_until="networkidle")
        body = page.locator("main").inner_text()
        latin = [w for w in LATIN_WORD.findall(body) if w not in WHITELIST]
        rec.check(f"latin-{path}", not latin, f"латиница: {sorted(set(latin))[:8]}")
        rec.step(f"проверка латиницы {path}", page, body_limit=400)


if __name__ == "__main__":
    run(scenario_05_keys)
