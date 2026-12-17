"""E2E-01: «Минимум» на семье из одного человека, разные цели ккал."""
from __future__ import annotations

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parent))
from alib import BASE, Recorder, accept_if_possible, open_week, run, setup_family  # noqa: E402

CASES = [
    ("1400", "2028-W10", "2028-03-06"),
    ("2000", "2028-W11", "2028-03-13"),
]


def scenario_minimum_single(page, rec: Recorder) -> None:
    for kcal, week, start in CASES:
        rows = None
        checked = setup_family(page, [("Маша", kcal)], preset="Минимум", no_repeat="2")
        rows = page.locator(".member-row").count()
        open_week(page, week)
        page.click('button[name="action"][value="next"]')
        page.wait_for_load_state("networkidle")
        page.click('button[name="action"][value="skip"]')
        page.wait_for_load_state("networkidle")
        page.fill('[name="start_date"]', start)
        page.select_option('[name="duration_days"]', "7")
        page.click('button[name="action"][value="generate"]')
        page.wait_for_load_state("networkidle", timeout=300000)
        h1 = page.locator("h1").first.inner_text().strip()
        body = page.locator("main").inner_text()
        slots = next((ln.strip() for ln in body.splitlines()
                      if "подобрать" in ln or "Заполнено" in ln), "")
        has_accept = page.locator('form[action="/accept"] button').count() > 0
        if has_accept:
            accepted = accept_if_possible(page)
            rec.check(f"minimum-single-{kcal}", "Меню" in accepted,
                      f"участников: {rows}; инструментов: {checked}; H1 «{h1}»; принято «{accepted}»")
        else:
            rec.check(f"minimum-single-{kcal}", False,
                      f"участников: {rows}; инструментов: {checked}; H1 «{h1}»; {slots}")
        rec.shot(page, f"минимум-один-{kcal}")


if __name__ == "__main__":
    run(scenario_minimum_single)
