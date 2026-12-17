"""E2E-01 (продолжение): «Минимум» на чистой анкете отдельной семьёй + чистый пресет."""
from __future__ import annotations

import sys
from datetime import date, timedelta
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parent))
from ahelpers import BASE, Recorder, run  # noqa: E402

# Недели без анкет (новые относительно accept.db).
WEEKS = ["2027-W20", "2027-W21", "2027-W22", "2027-W23"]


def setup(page, preset: str, extra: bool) -> int:
    page.goto(f"{BASE}/setup", wait_until="networkidle")
    page.check('[name="restrictions_answer"][value="none"]')
    page.locator(f'[data-preset]:has-text("{preset}")').first.click()
    page.wait_for_timeout(120)
    if extra:
        for tool_id in ["bowl", "lid", "knife", "board"]:
            box = page.locator(f'input[type="checkbox"][name="available_tool_ids"][value="{tool_id}"]')
            if box.count() and not box.first.is_checked():
                box.first.check()
    page.wait_for_timeout(120)
    count = page.locator('input[type="checkbox"][name="available_tool_ids"]:checked').count()
    page.click('form[action="/setup"] button')
    page.wait_for_load_state("networkidle")
    return count


def week(page, key: str, start: date) -> None:
    page.goto(f"{BASE}/?week={key}", wait_until="networkidle")
    page.locator('#new-calculation button[type="submit"]').click()
    page.wait_for_load_state("networkidle")
    page.click('button[name="action"][value="next"]')
    page.wait_for_load_state("networkidle")
    page.click('button[name="action"][value="skip"]')
    page.wait_for_load_state("networkidle")
    page.fill('[name="start_date"]', start.isoformat())
    page.select_option('[name="duration_days"]', "7")
    page.click('button[name="action"][value="generate"]')
    page.wait_for_load_state("networkidle", timeout=240000)
    page.wait_for_timeout(400)


def scenario_01b_minimum(page, rec: Recorder) -> None:
    today = date.today()
    base = today + timedelta(days=(7 - today.weekday()) % 7 or 7) + timedelta(weeks=14)
    # 1) Чистый пресет «Минимум» (ожидание исправления E2E-01: меню собирается).
    checked = setup(page, "Минимум", extra=False)
    week(page, WEEKS[0], base)
    h1 = page.locator("h1").first.inner_text().strip()
    body = page.locator("main").inner_text()
    slots = next((ln.strip() for ln in body.splitlines() if "Заполнено" in ln), "")
    accept = page.locator('form[action="/accept"] button').count()
    rec.check("minimum-clean-preset", accept > 0,
              f"отмечено инструментов: {checked}; H1 «{h1}»; {slots}; кнопок «Принять»: {accept}")
    rec.shot(page, "минимум-чистый-пресет")
    # 2) «Минимум» + бытовая утварь → меню должно приниматься.
    checked2 = setup(page, "Минимум", extra=True)
    week(page, WEEKS[1], base + timedelta(weeks=2))
    h1 = page.locator("h1").first.inner_text().strip()
    body = page.locator("main").inner_text()
    slots = next((ln.strip() for ln in body.splitlines() if "Заполнено" in ln), "")
    status = next((ln.strip() for ln in body.splitlines() if "проверено" in ln or "хватает" in ln), "")
    if page.locator('form[action="/accept"] button').count():
        page.locator('form[action="/accept"] button').first.click()
        page.wait_for_load_state("networkidle")
        accepted = page.locator("h1").first.inner_text().strip()
        rec.check("minimum-plus-utensils", True,
                  f"инструментов: {checked2}; H1 «{h1}»; {slots}; принято «{accepted}»")
    else:
        rec.check("minimum-plus-utensils", False,
                  f"инструментов: {checked2}; H1 «{h1}»; {slots}; статус «{status}»")
    rec.shot(page, "минимум-минимальный-набор")


if __name__ == "__main__":
    run(scenario_01b_minimum)
