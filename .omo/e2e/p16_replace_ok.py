"""Кейс 11: обычная замена и принятие после неё; КЕЙС 5b: конфликт двух вкладок с галочкой."""
from __future__ import annotations

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parent))
import bhelpers  # noqa: E402
from bhelpers import BASE, OUT, record, shot  # noqa: E402

WEEK = "2031-W07"


def open_replace(page) -> None:
    page.evaluate("""() => {
        for (const d of document.querySelectorAll('details')) {
            const s = d.querySelector(':scope > summary');
            if (s && s.textContent.includes('Заменить блюдо')) d.open = true;
        }
    }""")


def scenario_replace_ok(page, rec) -> None:
    page.goto(f"{BASE}/", wait_until="networkidle")
    page.locator('[data-mode-choice="admin"]').click()
    page.goto(f"{BASE}/plan?week={WEEK}", wait_until="networkidle")
    rev_before = page.locator("p.small.admin-only").first.inner_text()
    rec.events.append({"label": "КЕЙС 11 ревизия до замены", "ревизия": rev_before})

    # перебираем совместимые пары (день, приём, рецепт) пока сервер не примет замену
    attempts = []
    accept_done = False
    for day, meal in [("2", "zavtrak"), ("3", "obed"), ("4", "uzhin"), ("5", "zavtrak")]:
        page.goto(f"{BASE}/plan?week={WEEK}", wait_until="networkidle")
        open_replace(page)
        form = page.locator('form[action="/replace"]')
        options = form.locator('select[name="recipe_id"] option')
        # подходящий по типу приёма рецепт
        candidate = None
        for i in range(options.count()):
            text = options.nth(i).inner_text()
            if f"/ {meal}" in text or "zavtrak, obed, uzhin" in text:
                candidate = options.nth(i).get_attribute("value")
                cand_text = text
                break
        if candidate is None:
            attempts.append({"day": day, "meal": meal, "result": "нет подходящего рецепта"})
            continue
        form.locator('select[name="day"]').select_option(day)
        form.locator('select[name="meal"]').select_option(meal)
        form.locator('select[name="recipe_id"]').select_option(candidate)
        form.locator('button:has-text("Проверить замену")').click()
        page.wait_for_load_state("networkidle")
        url = page.url
        status_p = page.locator("p.status").first.inner_text() if page.locator("p.status").count() else ""
        attempts.append({"day": day, "meal": meal, "recipe": cand_text, "url": url,
                         "статус": status_p,
                         "h1": page.locator("h1:visible").first.inner_text()})
        if "/preview" in url:
            record(page, rec, "КЕЙС 11 предпросмотр замены")
            shot(page, rec, "КЕЙС11-предпросмотр-замены")
            accept = page.locator('form[action="/accept"] button')
            rec.events.append({"label": "КЕЙС 11 кнопка принятия", "count": accept.count()})
            if accept.count():
                accept.first.click()
                page.wait_for_load_state("networkidle")
                record(page, rec, "КЕЙС 11 замена принята")
                shot(page, rec, "КЕЙС11-замена-принята")
                rev_after = page.locator("p.small.admin-only").first.inner_text()
                rec.events.append({"label": "КЕЙС 11 ревизия после", "ревизия": rev_after,
                                   "url": page.url,
                                   "слот": page.locator(
                                       f'article[data-day="{day}"][data-meal="{meal}"] .meal-title'
                                   ).inner_text()})
                accept_done = True
            break
    rec.events.append({"label": "КЕЙС 11 попытки замены", "попытки": attempts, "принято": accept_done})

    # КЕЙС 5b: две вкладки с одинаковой формой галочки
    page.goto(f"{BASE}/shopping?week={WEEK}", wait_until="networkidle")
    tab2 = page.context.new_page()
    tab2.goto(f"{BASE}/shopping?week={WEEK}", wait_until="networkidle")
    idx = 4
    f1 = page.locator("form.shopping-check").nth(idx)
    f2 = tab2.locator("form.shopping-check").nth(idx)
    item = page.locator("article.shopping-item").nth(idx).locator(".shopping-name").inner_text()
    f1.locator('input[name="bought"]').uncheck() if f1.locator('input[name="bought"]').is_checked() \
        else f1.locator('input[name="bought"]').check()
    f1.locator("button").click()
    page.wait_for_load_state("networkidle")
    f2.locator('input[name="bought"]').check()
    f2.locator("button").click()
    tab2.wait_for_load_state("networkidle")
    record(tab2, rec, "КЕЙС 5b вторая вкладка: устаревшая галочка", {"позиция": item})
    shot(tab2, rec, "КЕЙС5-конфликт-двух-вкладок")
    rec.events.append({"label": "КЕЙС 5b итог", "позиция": item,
                       "url": tab2.url,
                       "h1": tab2.locator("h1:visible").first.inner_text(),
                       "текст": tab2.locator("main").inner_text()[:300]})
    tab2.close()


if __name__ == "__main__":
    bhelpers.run(scenario_replace_ok)