"""E2E-01: чистый пресет → сколько кандидатов по приёмам (режим админ) и генерация."""
from __future__ import annotations

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parent))
from alib import BASE, Recorder, open_week, run, setup_family  # noqa: E402

CASES = [
    ("Базовая кухня", "2027-W24", "1400"),
    ("С духовкой", "2027-W25", "1400"),
    ("Минимум", "2027-W26", "1400"),
]


def scenario_01_candidates(page, rec: Recorder) -> None:
    page.goto(f"{BASE}/", wait_until="networkidle")
    page.locator('[data-mode-choice="admin"]').click()
    for preset, week, kcal in CASES:
        checked = setup_family(page, [("Маша", kcal)], preset=preset, no_repeat="3")
        open_week(page, week)
        page.click('button[name="action"][value="next"]')
        page.wait_for_load_state("networkidle")
        page.click('button[name="action"][value="skip"]')
        page.wait_for_load_state("networkidle")
        page.goto(f"{BASE}/candidates?week={week}", wait_until="networkidle")
        text = page.locator("main").inner_text()
        cand = next((ln.strip() for ln in text.splitlines() if "Кандидатов:" in ln), "")
        other = next((ln.strip() for ln in text.splitlines() if "Другие причины" in ln), "")
        reasons = [ln.strip() for ln in text.splitlines() if "—" in ln and "рецепт" in ln][:8]
        rec.check(f"candidates-{preset}", True,
                  f"инструментов: {checked}; {cand}; {other}; {reasons}")
        page.goto(f"{BASE}/survey?week={week}&step=3", wait_until="networkidle")
        page.fill('[name="start_date"]', "2027-06-14")
        page.select_option('[name="duration_days"]', "7")
        page.click('button[name="action"][value="generate"]')
        page.wait_for_load_state("networkidle", timeout=300000)
        h1 = page.locator("h1").first.inner_text().strip()
        body = page.locator("main").inner_text()
        slots = next((ln.strip() for ln in body.splitlines() if "Заполнено" in ln), "")
        accept = page.locator('form[action="/accept"] button').count()
        rec.check(f"menu-{preset}", accept > 0,
                  f"H1 «{h1}»; {slots}; кнопок «Принять»: {accept}")
        rec.shot(page, f"пресет-{preset}")


if __name__ == "__main__":
    run(scenario_01_candidates)
