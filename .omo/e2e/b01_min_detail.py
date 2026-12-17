"""E2E-01: «Минимум» — какие рецепты доступны и почему не хватает ккал."""
from __future__ import annotations

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parent))
from alib import BASE, Recorder, open_week, run, setup_family  # noqa: E402


def scenario_minimum_detail(page, rec: Recorder) -> None:
    checked = setup_family(page, [("Маша", "1400")], preset="Минимум", no_repeat="2")
    open_week(page, "2027-W33")
    page.click('button[name="action"][value="next"]')
    page.wait_for_load_state("networkidle")
    page.click('button[name="action"][value="skip"]')
    page.wait_for_load_state("networkidle")
    page.fill('[name="start_date"]', "2027-08-16")
    page.select_option('[name="duration_days"]', "7")
    page.click('button[name="action"][value="generate"]')
    page.wait_for_load_state("networkidle", timeout=300000)
    body = page.locator("main").inner_text()
    rec.events.append({"label": "полный текст неудачи", "body": body[:4000]})
    page.goto(f"{BASE}/", wait_until="networkidle")
    page.locator('[data-mode-choice="admin"]').click()
    page.goto(f"{BASE}/candidates?week=2027-W33", wait_until="networkidle")
    cand = page.locator("main").inner_text()
    rec.events.append({"label": "кандидаты", "body": cand[:3000]})
    rec.check("minimum-detail", True, f"инструментов: {checked}")
    rec.shot(page, "минимум-кандидаты")


if __name__ == "__main__":
    run(scenario_minimum_detail)
