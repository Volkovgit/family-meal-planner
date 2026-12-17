"""E2E-02: меню на 31 день, 2 участника, «не повторять 3 дня» — таймаут или готовое меню."""
from __future__ import annotations

import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parent))
from alib import BASE, Recorder, accept_if_possible, open_week, run, setup_family  # noqa: E402


def scenario_02_long(page, rec: Recorder) -> None:
    checked = setup_family(page, [("Маша", "1600"), ("Петя", "1800")], no_repeat="3",
                           extra_tools=["measuring_cup", "measuring_spoons", "mixing_spoon",
                                        "kitchen_scale", "lid", "bowl", "grater", "oven",
                                        "baking_dish", "whisk", "pot", "colander"])
    week = "2029-W11"
    open_week(page, week)
    started = time.time()
    page.click('button[name="action"][value="next"]')
    page.wait_for_load_state("networkidle")
    page.click('button[name="action"][value="skip"]')
    page.wait_for_load_state("networkidle")
    page.fill('[name="start_date"]', "2029-03-12")
    page.select_option('[name="duration_days"]', "31")
    page.click('button[name="action"][value="generate"]')
    page.wait_for_load_state("networkidle", timeout=600000)
    elapsed = round(time.time() - started, 1)
    page.wait_for_timeout(300)
    h1 = page.locator("h1").first.inner_text().strip()
    body = page.locator("main").inner_text()
    status = page.locator("p.status").first.inner_text().strip()
    slots = next((ln.strip() for ln in body.splitlines()
                  if "собрано" in ln or "подобрать" in ln or "Заполнено" in ln), "")
    has_accept = page.locator('form[action="/accept"] button').count() > 0
    has_retry = page.locator('button:has-text("Повторить расчёт")').count() > 0
    rec.step("результат 31 день", page, body_limit=3000)
    rec.shot(page, "31-день-результат")
    if has_accept:
        accepted = accept_if_possible(page)
        rec.step("31 день принято", page, body_limit=800)
        rec.check("long-31", "Меню" in accepted,
                  f"инструментов: {checked}; время {elapsed} с; H1 «{h1}»; {slots}; "
                  f"принято «{accepted}»")
    else:
        rec.check("long-31", has_retry,
                  f"время {elapsed} с; H1 «{h1}»; статус «{status}»; {slots}; "
                  f"кнопка «Повторить расчёт»: {has_retry}; кнопок «Принять»: {has_accept}")
    # валюта/время не должны выглядеть битыми
    money_lines = [ln.strip() for ln in body.splitlines() if "₽" in ln or "коп" in ln]
    odd = [ln for ln in money_lines if any(token in ln for token in
                                            ("None", "nan", "inf", "Decimal", "0.0 ₽"))]
    rec.check("long-31-money", not odd,
              f"строк с деньгами: {len(money_lines)}; подозрительных: {odd[:3]}")
    rec.events.append({"label": "деньги и время", "note": " | ".join(money_lines[:6])})


if __name__ == "__main__":
    run(scenario_02_long)
