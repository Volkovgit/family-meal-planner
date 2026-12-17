"""E2E-13 (точная проверка): период с анкетой/черновиком без плана — нет ссылки «Принятое меню»."""
from __future__ import annotations

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parent))
from alib import BASE, Recorder, open_week, run, setup_family  # noqa: E402


def scenario_13(page, rec: Recorder) -> None:
    setup_family(page, [("Маша", "1800")], no_repeat="3")
    # Период только с анкетой.
    open_week(page, "2030-W30")
    page.goto(f"{BASE}/", wait_until="networkidle")
    rows = page.evaluate(
        "() => Array.from(document.querySelectorAll('#saved-weeks > .history-list > li'))"
        ".map(li => li.textContent.replace(/\\s+/g, ' ').trim())")
    target = [row for row in rows if row.startswith("2030-07-22")]
    rec.events.append({"label": "строка периода только с анкетой", "note": target})
    rec.check("survey-only-row", bool(target) and "Принятое меню" not in target[0],
              f"строка: {target}")
    # Период с черновиком, но без плана.
    page.goto(f"{BASE}/survey?week=2030-W31", wait_until="networkidle")
    page.locator('#new-calculation button[type="submit"]').click()
    page.wait_for_load_state("networkidle")
    page.goto(f"{BASE}/survey?week=2030-W31", wait_until="networkidle")
    page.goto(f"{BASE}/", wait_until="networkidle")
    rows = page.evaluate(
        "() => Array.from(document.querySelectorAll('#saved-weeks > .history-list > li'))"
        ".map(li => li.textContent.replace(/\\s+/g, ' ').trim())")
    target = [row for row in rows if row.startswith("2030-07-29")]
    rec.events.append({"label": "строка периода с черновиком", "note": target})
    rec.check("draft-only-row", bool(target) and "Принятое меню" not in target[0],
              f"строка: {target}")
    # Принятый период обязан иметь ссылку «Принятое меню».
    target = [row for row in rows if row.startswith("2030-05-27")]
    rec.check("accepted-row-has-link", bool(target) and "Принятое меню" in target[0],
              f"строка: {target}")


if __name__ == "__main__":
    run(scenario_13)
