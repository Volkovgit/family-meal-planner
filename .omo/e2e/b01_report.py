"""E2E-01 (как в отчёте): семья 2 человека 1400/1600 ккал, три пресета, меню на 7 дней."""
from __future__ import annotations

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parent))
from alib import BASE, Recorder, accept_if_possible, open_week, run, setup_family  # noqa: E402

CASES = [
    ("Базовая кухня", "2032-W10", "2032-03-01"),
    ("С духовкой", "2032-W11", "2032-03-08"),
    ("Минимум", "2032-W12", "2032-03-15"),
]


def scenario_01_report(page, rec: Recorder) -> None:
    for preset, week, start in CASES:
        checked = setup_family(page, [("Маша", "1400"), ("Петя", "1600")], preset=preset, no_repeat="3")
        open_week(page, week)
        page.click('button[name="action"][value="next"]')
        page.wait_for_load_state("networkidle")
        page.click('button[name="action"][value="skip"]')
        page.wait_for_load_state("networkidle")
        page.fill('[name="start_date"]', start)
        page.select_option('[name="duration_days"]', "7")
        page.click('button[name="action"][value="generate"]')
        page.wait_for_load_state("networkidle", timeout=900000)
        h1 = page.locator("h1").first.inner_text().strip()
        body = page.locator("main").inner_text()
        slots = next((ln.strip() for ln in body.splitlines()
                      if "подобрать" in ln or "Заполнено" in ln), "")
        status = page.locator("p.status").first.inner_text().strip()
        has_accept = page.locator('form[action="/accept"] button').count() > 0
        if has_accept:
            accepted = accept_if_possible(page)
            rec.check(f"preset-{preset}", "Меню" in accepted,
                      f"инструментов: {checked}; статус «{status}»; {slots}; принято «{accepted}»")
        else:
            reasons = [ln.strip() for ln in body.splitlines()
                       if "ккал" in ln or "техник" in ln or "заполнено" in ln][:3]
            rec.shot(page, f"пресет-{preset}-без-меню")
            rec.check(f"preset-{preset}", False,
                      f"инструментов: {checked}; H1 «{h1}»; статус «{status}»; {slots}; "
                      f"причины: {reasons}")


if __name__ == "__main__":
    run(scenario_01_report)
