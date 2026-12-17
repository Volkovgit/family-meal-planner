"""E2E-01: «Минимум» с типичной целью 2000 ккал (как в отчёте-первоисточнике)."""
from __future__ import annotations

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parent))
from alib import BASE, Recorder, accept_if_possible, open_week, run, setup_family  # noqa: E402


def scenario_minimum_2000(page, rec: Recorder) -> None:
    for label, kcal, week, start in [
        ("2000", "2000", "2027-W34", "2027-08-23"),
        ("1600", "1600", "2027-W35", "2027-08-30"),
        ("2400", "2400", "2027-W36", "2027-09-06"),
        ("1200", "1200", "2027-W37", "2027-09-13"),
    ]:
        checked = setup_family(page, [("Маша", kcal)], preset="Минимум", no_repeat="2")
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
        slots = next((ln.strip() for ln in body.splitlines() if "подобрать" in ln or "Заполнено" in ln), "")
        has_accept = page.locator('form[action="/accept"] button').count() > 0
        if has_accept:
            accepted = accept_if_possible(page)
            rec.check(f"minimum-{label}", "Меню" in accepted,
                      f"H1 «{h1}»; принято «{accepted}»")
        else:
            rec.check(f"minimum-{label}", False, f"H1 «{h1}»; {slots}")
        rec.shot(page, f"минимум-{label}")


if __name__ == "__main__":
    run(scenario_minimum_2000)
