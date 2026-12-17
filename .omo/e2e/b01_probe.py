"""Разведка: сколько рецептов проходит по каждому пресету, какие цели по ккал выполнимы."""
from __future__ import annotations

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parent))
from alib import BASE, Recorder, run, setup_family  # noqa: E402


def scenario_probe(page, rec: Recorder) -> None:
    for preset in ["Базовая кухня", "С духовкой", "Минимум"]:
        setup_family(page, [("Маша", "1600"), ("Петя", "1800")], preset=preset, no_repeat="3")
        page.goto(f"{BASE}/candidates?week=2027-W14", wait_until="networkidle")
        text = page.locator("main").inner_text()
        counts = [ln.strip() for ln in text.splitlines() if "Кандидатов" in ln]
        rec.check(f"candidates-{preset}", True, f"{counts[:2]}")
        page.goto(f"{BASE}/", wait_until="networkidle")
        page.locator('#new-calculation button[type="submit"]').click()
        page.wait_for_load_state("networkidle")
        page.click('button[name="action"][value="next"]')
        page.wait_for_load_state("networkidle")
        page.click('button[name="action"][value="skip"]')
        page.wait_for_load_state("networkidle")
        page.fill('[name="start_date"]', "2027-04-05")
        page.select_option('[name="duration_days"]', "7")
        page.click('button[name="action"][value="generate"]')
        page.wait_for_load_state("networkidle", timeout=300000)
        h1 = page.locator("h1").first.inner_text().strip()
        accept = page.locator('form[action="/accept"] button').count()
        rec.check(f"menu-{preset}", accept > 0, f"H1 «{h1}»; кнопок принять: {accept}")
        page.goto(f"{BASE}/?week=2027-W14", wait_until="networkidle")


if __name__ == "__main__":
    run(scenario_probe)
