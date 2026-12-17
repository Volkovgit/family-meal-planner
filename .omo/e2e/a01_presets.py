"""E2E-01: три пресета инструментов → сохранение → меню на 7 дней → приём.

Пресет + доступное «с лёгкой рукой» (мерная посуда, миска, крышка, венчик,
тёрка, ложка) — как описано в findings-browser.md; плюс фиксируем, сколько
рецептов даёт чистый пресет (ожидание исправления E2E-01).
"""
from __future__ import annotations

import json
import sys
from datetime import date, timedelta
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parent))
from ahelpers import BASE, Recorder, run  # noqa: E402

PRESETS = ["Базовая кухня", "С духовкой", "Минимум"]
WEEKS = {"Базовая кухня": "2027-W15", "С духовкой": "2027-W16", "Минимум": "2027-W17"}
EXTRA = ["measuring_cup", "measuring_spoons", "bowl", "lid", "whisk", "grater", "spoon",
         "board", "knife", "colander"]


def fill_setup(page, preset: str, rec: Recorder) -> None:
    page.goto(f"{BASE}/setup", wait_until="networkidle")
    while page.locator(".member-row").count() < 2:
        page.click("#add-member")
    for index, (label, kcal) in enumerate([("Маша", "2000"), ("Петя", "2400")]):
        row = page.locator(".member-row").nth(index)
        row.locator('[name="member_label"]').fill(label)
        row.locator('[name="member_kcal"]').fill(kcal)
    page.check('[name="restrictions_answer"][value="none"]')
    page.locator(f'[data-preset]:has-text("{preset}")').first.click()
    page.wait_for_timeout(150)
    preset_checked = page.locator('[name="available_tool_ids"]:checked').count()
    for tool_id in EXTRA:
        box = page.locator(f'input[type="checkbox"][name="available_tool_ids"][value="{tool_id}"]')
        if box.count() and not box.first.is_checked():
            box.first.check()
    page.wait_for_timeout(150)
    total_checked = page.locator('[name="available_tool_ids"]:checked').count()
    page.fill('[name="no_repeat_days"]', "3")
    page.click('form[action="/setup"] button')
    page.wait_for_load_state("networkidle")
    rec.check(f"preset-{preset}-checked", preset_checked > 0,
              f"клик по «{preset}» отметил инструментов: {preset_checked} (итого с общими: {total_checked})")


def start_week(page, week: str) -> None:
    page.goto(f"{BASE}/?week={week}", wait_until="networkidle")
    page.locator('#new-calculation button[type="submit"]').click()
    page.wait_for_load_state("networkidle")


def scenario_01_presets(page, rec: Recorder) -> None:
    today = date.today()
    base_start = today + timedelta(days=(7 - today.weekday()) % 7 or 7) + timedelta(weeks=8)
    for offset, preset in enumerate(PRESETS):
        fill_setup(page, preset, rec)
        week = WEEKS[preset]
        start_week(page, week)
        page.click('button[name="action"][value="next"]')
        page.wait_for_load_state("networkidle")
        page.click('button[name="action"][value="skip"]')
        page.wait_for_load_state("networkidle")
        page.fill('[name="start_date"]', (base_start + timedelta(weeks=offset * 2)).isoformat())
        page.select_option('[name="duration_days"]', "7")
        page.click('button[name="action"][value="generate"]')
        page.wait_for_load_state("networkidle", timeout=240000)
        page.wait_for_timeout(500)
        rec.step(f"результат меню ({preset})", page, body_limit=1200)
        h1 = page.locator("h1").first.inner_text().strip()
        body = page.locator("main").inner_text()
        slots = next((ln.strip() for ln in body.splitlines() if "Заполнено" in ln), "")
        status = next((ln.strip() for ln in body.splitlines()
                       if "проверено" in ln or "Не удалось" in ln or "не хватает" in ln.lower()), "")
        accept = page.locator('form[action="/accept"] button')
        if accept.count():
            accept.first.click()
            page.wait_for_load_state("networkidle")
            rec.step(f"меню принято ({preset})", page, body_limit=800)
            accepted = page.locator("h1").first.inner_text().strip()
            accepted_status = page.locator("p.status").first.inner_text().strip()
            rec.check(f"menu-{preset}", "Меню" in accepted,
                      f"H1: «{h1}», {slots}; статус: «{status}»; принято: «{accepted}» / «{accepted_status}»")
        else:
            rec.shot(page, f"preset-{preset}-без-принятия")
            rec.check(f"menu-{preset}", False,
                      f"кнопки «Принять» нет. H1: «{h1}», {slots}; статус: «{status}»; "
                      f"причина: {[ln for ln in body.splitlines() if 'причин' in ln or 'ингредиент' in ln][:3]}")


if __name__ == "__main__":
    run(scenario_01_presets)
