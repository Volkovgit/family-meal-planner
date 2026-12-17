"""E2E-02: 31 день с полным набором техники (38+ инструментов), 2 участника, no_repeat=3."""
from __future__ import annotations

import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parent))
from alib import BASE, Recorder, accept_if_possible, open_week, run, setup_family  # noqa: E402

ALL = ["oven", "stove", "multicooker", "microwave", "blender", "broiler", "pot", "pan",
       "two_frying_pans", "knife", "board", "baking_dish", "whisk", "colander", "sieve",
       "measuring_cup", "measuring_spoons", "kitchen_scale", "mixing_spoon", "lid", "bowl",
       "grater", "spoon", "slotted_spoon", "spatula", "masher", "draining_container",
       "can_opener", "baking_tray", "baking_sheet", "foil", "parchment", "towel",
       "paper_towel", "serving_plate", "airtight_container", "cooling_rack", "oven_gloves"]


def scenario_02_full(page, rec: Recorder) -> None:
    checked = setup_family(page, [("Маша", "1600"), ("Петя", "1800")],
                           extra_tools=ALL, no_repeat="3")
    week = "2029-W12"
    open_week(page, week)
    started = time.time()
    page.click('button[name="action"][value="next"]')
    page.wait_for_load_state("networkidle")
    page.click('button[name="action"][value="skip"]')
    page.wait_for_load_state("networkidle")
    page.fill('[name="start_date"]', "2029-03-19")
    page.select_option('[name="duration_days"]', "31")
    page.click('button[name="action"][value="generate"]')
    page.wait_for_load_state("networkidle", timeout=900000)
    elapsed = round(time.time() - started, 1)
    page.wait_for_timeout(300)
    h1 = page.locator("h1").first.inner_text().strip()
    body = page.locator("main").inner_text()
    status = page.locator("p.status").first.inner_text().strip()
    slots = next((ln.strip() for ln in body.splitlines()
                  if "собрано" in ln or "подобрать" in ln or "Заполнено" in ln), "")
    has_accept = page.locator('form[action="/accept"] button').count() > 0
    has_retry = page.locator('button:has-text("Повторить расчёт")').count() > 0
    rec.step("результат 31 день (полный набор)", page, body_limit=3000)
    rec.shot(page, "31-день-полный-набор")
    if has_accept:
        accepted = accept_if_possible(page)
        rec.step("31 день принят", page, body_limit=1200)
        rec.check("long-31-full", "Меню" in accepted,
                  f"инструментов: {checked}; время {elapsed} с; H1 «{h1}»; {slots}; принято «{accepted}»")
    else:
        timed = "прерван по времени" in h1 or "прерван по времени" in body
        rec.check("long-31-full", has_retry,
                  f"инструментов: {checked}; время {elapsed} с; H1 «{h1}»; статус «{status}»; {slots}; "
                  f"признак таймаута: {timed}; кнопка «Повторить расчёт»: {has_retry}; "
                  f"кнопок «Принять»: {has_accept}")
    money_lines = [ln.strip() for ln in body.splitlines() if "₽" in ln or "коп" in ln]
    odd = [ln for ln in money_lines if any(token in ln for token in
                                            ("None", "nan", "inf", "Decimal"))]
    rec.check("long-31-full-money", not odd,
              f"строк с деньгами: {len(money_lines)}; подозрительных: {odd[:3]}")
    typo = "на 31 дней" in body
    rec.check("long-31-full-plural", not typo,
              f"«на 31 дней» в тексте: {typo}")


if __name__ == "__main__":
    run(scenario_02_full)
