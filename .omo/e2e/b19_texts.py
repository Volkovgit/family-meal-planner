"""E2E-19/20/21/22: склонения дней и порций, выделение шага анкеты,
«Меню»/«Покупки» не в один якорь, «Анкета» доступна."""
from __future__ import annotations

import re
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parent))
from alib import BASE, Recorder, open_week, run, setup_family  # noqa: E402


def scenario_19_texts(page, rec: Recorder) -> None:
    setup_family(page, [("Маша", "1800"), ("Петя", "2200")], no_repeat="3")
    week = "2031-W22"
    open_week(page, week)
    body1 = page.locator("main").inner_text()
    # Шаг 1: выделенный шаг.
    step = page.evaluate(
        "() => { const li = document.querySelector('.step-list li[aria-current=step]');"
        " if (!li) return null; const cs = getComputedStyle(li);"
        " return {text: li.textContent.trim(), color: cs.color, weight: cs.fontWeight,"
        " decoration: cs.textDecorationLine}; }")
    rec.check("step-highlight-1", step is not None and step["weight"] in ("700", "bold"),
              f"шаг 1: {step}")
    rec.shot(page, "шаг-1-выделен")
    page.click('button[name="action"][value="next"]')
    page.wait_for_load_state("networkidle")
    step2 = page.evaluate(
        "() => { const li = document.querySelector('.step-list li[aria-current=step]');"
        " if (!li) return null; const cs = getComputedStyle(li);"
        " return {text: li.textContent.trim(), color: cs.color, weight: cs.fontWeight}; }")
    rec.check("step-highlight-2", step2 is not None and step2["weight"] in ("700", "bold"),
              f"шаг 2: {step2}")
    rec.shot(page, "шаг-2-выделен")
    page.click('button[name="action"][value="next"]')
    page.wait_for_load_state("networkidle")
    step3 = page.evaluate(
        "() => { const li = document.querySelector('.step-list li[aria-current=step]');"
        " if (!li) return null; const cs = getComputedStyle(li);"
        " return {text: li.textContent.trim(), color: cs.color, weight: cs.fontWeight}; }")
    rec.check("step-highlight-3", step3 is not None and step3["weight"] in ("700", "bold"),
              f"шаг 3: {step3}")
    options = page.evaluate(
        "() => Array.from(document.querySelectorAll('select[name=duration_days] option'))"
        ".map(o => ({value: o.value, text: o.textContent.trim()}))")
    rec.check("duration-labels", any("7 дней" in o["text"] for o in options)
              and any("31 день" in o["text"] for o in options),
              f"варианты длительности: {options}; «31 дней»: "
              f"{[o for o in options if '31 дней' in o['text']]}")
    # Навигация шага 3: «Меню» и «Покупки» не ведут в один адрес.
    nav = page.evaluate(
        "() => Array.from(document.querySelectorAll('header nav a'))"
        ".map(a => ({text: a.textContent.trim(), href: a.getAttribute('href')}))")
    rec.events.append({"label": "навигация шага 3", "note": nav})
    menu_link = next((a for a in nav if a["text"].startswith("🍽️")), None)
    shop_link = next((a for a in nav if a["text"].startswith("🛒")), None)
    survey_link = next((a for a in nav if a["text"].startswith("📝")), None)
    rec.check("nav-distinct", menu_link and shop_link
              and menu_link["href"] != shop_link["href"],
              f"«Меню» → {menu_link and menu_link['href']}; "
              f"«Покупки» → {shop_link and shop_link['href']}")
    rec.check("nav-survey", survey_link is not None and "/survey" in (survey_link["href"] or ""),
              f"«Анкета» → {survey_link}")
    # Переход по «Меню» и «Покупки» с шага 3.
    if menu_link and "#" in (menu_link["href"] or ""):
        page.goto(f"{BASE}{menu_link['href']}", wait_until="networkidle")
        rec.check("nav-menu-target", "new-calculation" not in page.url,
                  f"по «Меню» открылось: {page.url}")
    # 7 дней и 31 день в заголовках.
    page.fill('[name="start_date"]', "2031-05-26")
    page.select_option('[name="duration_days"]', "7")
    page.click('button[name="action"][value="generate"]')
    page.wait_for_load_state("networkidle", timeout=600000)
    h1_7 = page.locator("h1").first.inner_text().strip()
    body = page.locator("main").inner_text()
    rec.check("days-7", "7 дней" in h1_7 and "7 дней" not in h1_7.lower().replace(
        "7 дней", "", 1) + "дней дней",
        f"H1 результата: «{h1_7}»")
    # Кнопка принятия: «Принять меню на 7 дней».
    accept = page.locator('form[action="/accept"] button')
    accept_text = accept.first.inner_text().strip() if accept.count() else ""
    rec.check("accept-button-text", "Принять меню на 7 дней" in accept_text,
              f"кнопка: «{accept_text}»")
    # Порции: «1 порция» / «4 порции» — ищем в раскрытых блоках.
    portions = page.evaluate(
        "() => Array.from(document.querySelectorAll('.day-card')).map(card => card.innerText)"
        ".join('\\n')")
    has_one = "1 порция" in portions
    has_four = "4 порции" in portions
    has_bad = bool(re.search(r"\b(1 порций|2 порций|4 порция|1 порции)\b", portions))
    rec.check("portions-word", has_one and has_four and not has_bad,
              f"«1 порция»: {has_one}; «4 порции»: {has_four}; странные формы: {has_bad}")
    rec.events.append({"label": "строки порций", "note":
                       [ln for ln in portions.splitlines() if "порц" in ln][:6]})
    # 31 день в заголовке результата и кнопке.
    page.goto(f"{BASE}/survey?week=2031-W23", wait_until="networkidle")
    page.click('button[name="action"][value="next"]')
    page.wait_for_load_state("networkidle")
    page.click('button[name="action"][value="skip"]')
    page.wait_for_load_state("networkidle")
    body = page.locator("main").inner_text()
    rec.check("survey-31-label", "31 день" in body and "31 дней" not in body,
              f"«31 день»: {'31 день' in body}; «31 дней»: {'31 дней' in body}")


if __name__ == "__main__":
    run(scenario_19_texts)
