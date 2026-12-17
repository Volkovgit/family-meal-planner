"""E2E-01: генерация меню после каждого пресета (даты — свои, без коллизий недель)."""
from __future__ import annotations

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parent))
from alib import BASE, Recorder, accept_if_possible, open_week, run, setup_family  # noqa: E402

CASES = [
    ("Базовая кухня", "2027-W30", "2027-07-26"),
    ("С духовкой", "2027-W31", "2027-08-02"),
    ("Минимум", "2027-W32", "2027-08-09"),
]


def scenario_01_generate(page, rec: Recorder) -> None:
    for preset, week, start in CASES:
        checked = setup_family(page, [("Маша", "1400")], preset=preset, no_repeat="2")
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
        slots = next((ln.strip() for ln in body.splitlines() if "Заполнено" in ln), "")
        status = page.locator("p.status").first.inner_text().strip()
        has_accept = page.locator('form[action="/accept"] button').count() > 0
        if has_accept:
            accepted = accept_if_possible(page)
            rec.check(f"menu-{preset}", "Меню" in accepted,
                      f"инструментов: {checked}; H1 «{h1}»; {slots}; принято «{accepted}»")
        else:
            reasons = [ln.strip() for ln in body.splitlines()
                       if "ккал" in ln or "техник" in ln or "заполнено" in ln][:4]
            rec.shot(page, f"пресет-{preset}-без-меню")
            rec.check(f"menu-{preset}", False,
                      f"инструментов: {checked}; H1 «{h1}»; {slots}; статус «{status}»; "
                      f"причины: {reasons}")


if __name__ == "__main__":
    run(scenario_01_generate)
