"""Кейс 7b: «Принятое меню» для недели только с черновиками (без принятого плана)."""
from __future__ import annotations

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parent))
import bhelpers  # noqa: E402
from bhelpers import BASE, record, shot  # noqa: E402

DRAFT_ONLY = "2033-05-01-P31"


def scenario_draft_only_history(page, rec) -> None:
    page.goto(f"{BASE}/", wait_until="networkidle")
    page.locator('[data-mode-choice="admin"]').click()

    page.goto(f"{BASE}/?week={DRAFT_ONLY}", wait_until="networkidle")
    record(page, rec, "главная: неделя только с черновиками")
    row = page.locator("#saved-weeks > ul > li").filter(has_text="2033-05-01")
    rec.events.append({"label": "строка истории", "текст": row.first.inner_text() if row.count() else "<нет>"})

    link = row.first.locator('a:has-text("Принятое меню")')
    if link.count():
        href = link.first.get_attribute("href")
        resp = page.goto(f"{BASE}{href}", wait_until="networkidle")
        record(page, rec, f"переход «Принятое меню» {href}",
               {"http_status": resp.status if resp else None})
        shot(page, rec, "КЕЙС7b-переход")
    else:
        rec.events.append({"label": "ссылки «Принятое меню» нет", "count": 0})

    # прямой /plan?week= для недели с черновиком
    resp = page.goto(f"{BASE}/plan?week={DRAFT_ONLY}", wait_until="networkidle")
    record(page, rec, "прямой /plan?week= для недели с черновиком",
           {"http_status": resp.status if resp else None})
    shot(page, rec, "КЕЙС7b-прямой-план")

    # /shopping?week= тоже
    resp = page.goto(f"{BASE}/shopping?week={DRAFT_ONLY}", wait_until="networkidle")
    record(page, rec, "прямой /shopping?week= для недели с черновиком",
           {"http_status": resp.status if resp else None})
    shot(page, rec, "КЕЙС7b-прямые-покупки")


if __name__ == "__main__":
    bhelpers.run(scenario_draft_only_history)