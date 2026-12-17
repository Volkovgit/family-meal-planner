"""Кейс 2: генерация на 31 день и замер времени. Плюс проверка, что 7 дней работает."""
from __future__ import annotations

import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parent))
import bhelpers  # noqa: E402
from bhelpers import BASE, record, shot  # noqa: E402


def select_all_tools(page) -> None:
    page.goto(f"{BASE}/setup", wait_until="networkidle")
    boxes = page.locator('input[name="available_tool_ids"]')
    for index in range(boxes.count()):
        box = boxes.nth(index)
        if not box.is_checked():
            box.check()
    page.click('button:has-text("Сохранить семью")')
    page.wait_for_load_state("networkidle")


def run_period(page, rec, week: str, duration: int, day0: str) -> dict:
    page.goto(f"{BASE}/?week={week}", wait_until="networkidle")
    page.locator('#new-calculation button[type="submit"]').click()
    page.wait_for_load_state("networkidle")
    page.wait_for_selector('form[action^="/survey/"]')
    page.click('button[name="action"][value="next"]')
    page.wait_for_load_state("networkidle")
    page.click('button[name="action"][value="skip"]')
    page.wait_for_load_state("networkidle")
    page.fill('[name="start_date"]', day0)
    page.select_option('[name="duration_days"]', str(duration))
    started = time.time()
    timed_out = False
    try:
        page.locator('button[name="action"][value="generate"]').click(timeout=300000)
        page.wait_for_load_state("networkidle", timeout=300000)
    except Exception:
        timed_out = True
    elapsed = time.time() - started
    h1 = page.locator("h1:visible").first.inner_text()
    status = page.locator("p.status").first.inner_text() if page.locator("p.status").count() else ""
    reasons = [li.inner_text() for li in page.locator("section.card li.warn").all()]
    accept = page.locator('form[action="/accept"] button').count()
    filled = ""
    if page.locator("progress").count():
        filled = page.locator("section[aria-label='Заполнение меню'] strong").first.inner_text()
    return {"week": week, "duration": duration, "elapsed_s": round(elapsed, 2), "timed_out": timed_out,
            "h1": h1, "status": status, "reasons": reasons[:6], "accept": accept, "filled": filled}


def scenario_long_period(page, rec) -> None:
    page.goto(f"{BASE}/", wait_until="networkidle")
    page.locator('[data-mode-choice="admin"]').click()
    select_all_tools(page)

    results = []
    # 31 день
    results.append(run_period(page, rec, "2029-03-01-P31", 31, "2029-03-01"))
    record(page, rec, "генерация 31 день", {"result": results[-1]})
    shot(page, rec, "31-день-результат")

    # контроль: 7 дней на том же каталоге
    results.append(run_period(page, rec, "2029-W18", 7, "2029-04-30"))
    record(page, rec, "генерация 7 дней (контроль)", {"result": results[-1]})
    shot(page, rec, "7-дней-контроль")

    (bhelpers.OUT / "long-period-result.json").write_text(
        __import__("json").dumps(results, ensure_ascii=False, indent=2), encoding="utf-8")
    record(page, rec, "ИТОГ", {"results": results})


if __name__ == "__main__":
    import json  # noqa: F401

    bhelpers.run(scenario_long_period)
