"""E2E-20/21/22 (уточнение): склонения порций на принятом меню, 31 день в заголовке, ссылки."""
from __future__ import annotations

import re
import sqlite3
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parent))
from alib import BASE, Recorder, accept_if_possible, open_week, run, setup_family  # noqa: E402


def scenario_20_portions(page, rec: Recorder) -> None:
    setup_family(page, [("Маша", "1800"), ("Петя", "2200")], no_repeat="3")
    week = "2031-W24"
    open_week(page, week)
    page.click('button[name="action"][value="next"]')
    page.wait_for_load_state("networkidle")
    page.click('button[name="action"][value="skip"]')
    page.wait_for_load_state("networkidle")
    page.fill('[name="start_date"]', "2031-06-09")
    page.select_option('[name="duration_days"]', "7")
    page.click('button[name="action"][value="generate"]')
    page.wait_for_load_state("networkidle", timeout=600000)
    h1 = page.locator("h1").first.inner_text().strip()
    accept = page.locator('form[action="/accept"] button')
    accept_text = accept.first.inner_text().strip() if accept.count() else ""
    rec.check("result-h1-7", "Меню на 7 дней" in h1, f"H1: «{h1}»")
    rec.check("accept-button-text", "Принять меню на 7 дней" in accept_text,
              f"кнопка: «{accept_text}»")
    # Раскрываем все «Порции для семьи» в результатирующем меню.
    for details in page.locator("details").filter(has=page.locator("summary:text-is('Порции для семьи')")).all():
        details.locator("summary").first.click()
    page.wait_for_timeout(200)
    portions = page.locator(".day-card").all_inner_texts()
    text = "\n".join(portions)
    has_one = "1\xa0порция" in text or "1 порция" in text
    has_four = "4\xa0порции" in text or "4 порции" in text
    has_five = "5\xa0порций" in text or "5 порций" in text
    weird = re.findall(r"\d+\xa0?порц(?:ия|ии|ий)\b", text)
    bad_forms = [w for w in weird if re.search(r"(^|\s)(1|21|31)\s*порции|(^|\s)(2|3|4|22|23|24)\s*порция"
                                               r"|(^|\s)(5|6|7|8|9|0)\s*порция", w)]
    rec.check("portions-word", has_one and has_four and not bad_forms,
              f"«1 порция»: {has_one}; «4 порции»: {has_four}; «5 порций»: {has_five}; "
              f"примеры: {sorted(set(weird))[:8]}")
    if accept.count():
        accept.first.click()
        page.wait_for_load_state("networkidle")
        page.locator('[data-mode-choice="admin"]').click()
        page.wait_for_timeout(100)
        plan = page.locator("main").inner_text()
        rec.events.append({"label": "принятое меню", "note": plan[:500]})
    # 31 день в заголовке и в кнопке шага 3.
    page.goto(f"{BASE}/?week=2031-W25", wait_until="networkidle")
    page.locator('#new-calculation button[type="submit"]').click()
    page.wait_for_load_state("networkidle")
    page.click('button[name="action"][value="next"]')
    page.wait_for_load_state("networkidle")
    page.click('button[name="action"][value="skip"]')
    page.wait_for_load_state("networkidle")
    body = page.locator("main").inner_text()
    rec.check("survey-31-label", "31 день" in body and "31 дней" not in body,
              f"«31 день»: {'31 день' in body}; «31 дней»: {'31 дней' in body}")
    page.fill('[name="start_date"]', "2031-06-16")
    page.select_option('[name="duration_days"]', "31")
    page.click('button[name="action"][value="generate"]')
    page.wait_for_load_state("networkidle", timeout=900000)
    h1 = page.locator("h1").first.inner_text().strip()
    body = page.locator("main").inner_text()
    accept = page.locator('form[action="/accept"] button')
    accept_text = accept.first.inner_text().strip() if accept.count() else ""
    rec.check("result-31", "31 день" in h1 and "31 дней" not in body,
              f"H1: «{h1}»; кнопка: «{accept_text}»; «31 дней» в тексте: {'31 дней' in body}")
    rec.shot(page, "31-день-тексты")


if __name__ == "__main__":
    run(scenario_20_portions)
