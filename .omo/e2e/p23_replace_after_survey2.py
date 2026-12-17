"""Кейс 12 (v2): замена блюда после повторного сохранения анкеты недели."""
from __future__ import annotations

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parent))
import bhelpers  # noqa: E402
from bhelpers import BASE, finish_survey, open_week, record, shot  # noqa: E402

WEEK = "2035-W06"
START = "2035-02-05"


def open_replace(page) -> None:
    page.evaluate("""() => {
        for (const d of document.querySelectorAll('details')) {
            const s = d.querySelector(':scope > summary');
            if (s && (s.textContent.includes('Заменить блюдо') || s.textContent.includes('Изменить порции'))) d.open = true;
        }
    }""")


def do_replace(page, rec, label: str) -> dict:
    page.goto(f"{BASE}/plan?week={WEEK}", wait_until="networkidle")
    version = page.locator('form[action="/replace"] input[name="version"]').get_attribute("value")
    open_replace(page)
    form = page.locator('form[action="/replace"]')
    options = form.locator('select[name="recipe_id"] option')
    target = None
    for i in range(options.count()):
        if options.nth(i).inner_text().startswith("#23 "):
            target = options.nth(i).get_attribute("value")
            break
    form.locator('select[name="day"]').select_option("4")
    form.locator('select[name="meal"]').select_option("obed")
    form.locator('select[name="recipe_id"]').select_option(target)
    inputs = form.locator('input[name^="servings_"]')
    for i in range(inputs.count()):
        inputs.nth(i).fill("2")
    form.locator('button:has-text("Проверить замену")').click()
    page.wait_for_load_state("networkidle")
    info = {"label": label, "version": version, "url": page.url,
            "h1": page.locator("h1:visible").first.inner_text(),
            "текст": page.locator("main").inner_text()[:500]}
    record(page, rec, label, {"version": version})
    shot(page, rec, label)
    return info


def scenario_replace_after_survey(page, rec) -> None:
    page.goto(f"{BASE}/", wait_until="networkidle")
    page.locator('[data-mode-choice="admin"]').click()

    open_week(page, WEEK)
    finish_survey(page, duration=7, start=START)
    accept = page.locator('form[action="/accept"] button')
    if not accept.count():
        rec.events.append({"label": "меню не собралось", "текст":
                           page.locator("main").inner_text()[:500]})
        return
    accept.first.click()
    page.wait_for_load_state("networkidle")
    record(page, rec, "меню принято")
    shot(page, rec, "К12-принято")

    before = do_replace(page, rec, "К12 замена ДО правки анкеты")

    # пользователь просто открывает анкету и жмёт «Сохранить выбор» на шаге 1
    page.goto(f"{BASE}/survey?week={WEEK}", wait_until="networkidle")
    page.click('button[name="action"][value="save"]')
    page.wait_for_load_state("networkidle")
    record(page, rec, "К12 анкета сохранена на шаге 1")

    after = do_replace(page, rec, "К12 замена ПОСЛЕ сохранения анкеты")
    rec.events.append({"label": "К12 сравнение", "до": before["url"], "после": after["url"],
                       "текст_после": after["текст"]})

    # осталось ли меню активным и можно ли принять после ошибки
    page.goto(f"{BASE}/plan?week={WEEK}", wait_until="networkidle")
    rec.events.append({"label": "К12 меню после", "h1": page.locator("h1:visible").first.inner_text(),
                       "статус": page.locator("p.status").first.inner_text()})


if __name__ == "__main__":
    bhelpers.run(scenario_replace_after_survey)