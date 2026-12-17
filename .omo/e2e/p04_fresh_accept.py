"""Свежий принятый план на run2.db: генерация → принятие → меню (основа для кейсов 3, 5, 9, 10, 11)."""
from __future__ import annotations

import sys
import time
from datetime import date, timedelta
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parent))
import bhelpers  # noqa: E402
from bhelpers import BASE, finish_survey, open_week, record, shot  # noqa: E402

WEEK = "2031-W07"
START = "2031-02-10"  # понедельник


def scenario_fresh_accept(page, rec) -> None:
    page.goto(f"{BASE}/", wait_until="networkidle")
    page.locator('[data-mode-choice="admin"]').click()

    open_week(page, WEEK)
    record(page, rec, f"анкета {WEEK}")
    started = time.time()
    finish_survey(page, duration=7, start=START)
    elapsed = round(time.time() - started, 1)
    record(page, rec, "результат генерации", {"elapsed_s": elapsed})
    shot(page, rec, "результат-свежая-неделя")

    accept = page.locator('form[action="/accept"] button')
    rec.events.append({"label": "кнопка принятия", "count": accept.count(),
                       "status": page.locator("p.status").first.inner_text()})
    if not accept.count():
        return
    accept.first.click()
    page.wait_for_load_state("networkidle")
    record(page, rec, "принятое меню")
    shot(page, rec, "принятое-меню")
    rec.events.append({"label": "url принятого", "url": page.url})


if __name__ == "__main__":
    bhelpers.run(scenario_fresh_accept)
