"""Кейс 12: замена блюда после правки анкеты недели (свежее воспроизведение 409 с id)."""
from __future__ import annotations

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parent))
import bhelpers  # noqa: E402
from bhelpers import BASE, OUT, finish_survey, open_week, record, shot  # noqa: E402

WEEK = "2034-W06"
START = "2034-02-06"


def open_replace(page) -> None:
    page.evaluate("""() => {
        for (const d of document.querySelectorAll('details')) {
            const s = d.querySelector(':scope > summary');
            if (s && (s.textContent.includes('Заменить блюдо') || s.textContent.includes('Изменить порции'))) d.open = true;
        }
    }""")


def scenario_replace_after_survey(page, rec) -> None:
    page.goto(f"{BASE}/", wait_until="networkidle")
    page.locator('[data-mode-choice="admin"]').click()

    # 1. новая неделя → генерация → принятие
    open_week(page, WEEK)
    finish_survey(page, duration=7, start=START)
    accept = page.locator('form[action="/accept"] button')
    rec.events.append({"label": "генерация: кнопка принятия", "count": accept.count(),
                       "статус": page.locator("p.status").first.inner_text()})
    if not accept.count():
        return
    accept.first.click()
    page.wait_for_load_state("networkidle")
    record(page, rec, "меню принято")
    shot(page, rec, "К12-принято")

    # 2. контрольная замена ДО правки анкеты
    page.goto(f"{BASE}/plan?week={WEEK}", wait_until="networkidle")
    version_before = page.locator('form[action="/replace"] input[name="version"]').get_attribute("value")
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
    record(page, rec, "К12 контрольная замена до правки анкеты", {"version": version_before})
    shot(page, rec, "К12-замена-до-правки")

    # 3. пользователь правит анкету недели (шаг 1 → сохранить)
    page.goto(f"{BASE}/survey?week={WEEK}", wait_until="networkidle")
    page.click('button[name="action"][value="save"]')
    page.wait_for_load_state("networkidle")
    record(page, rec, "К12 анкета сохранена повторно")
    page.goto(f"{BASE}/survey?week={WEEK}&step=2", wait_until="networkidle")
    page.click('button[name="action"][value="save"]')
    page.wait_for_load_state("networkidle")
    record(page, rec, "К12 анкета сохранена ещё раз (шаг 2)")

    # 4. возвращаемся в меню и пробуем заменить блюдо
    page.goto(f"{BASE}/plan?week={WEEK}", wait_until="networkidle")
    version_after = page.locator('form[action="/replace"] input[name="version"]').get_attribute("value")
    open_replace(page)
    form = page.locator('form[action="/replace"]')
    options = form.locator('select[name="recipe_id"] option')
    form.locator('select[name="day"]').select_option("4")
    form.locator('select[name="meal"]').select_option("obed")
    form.locator('select[name="recipe_id"]').select_option(index=0)
    form.locator('button:has-text("Проверить замену")').click()
    page.wait_for_load_state("networkidle")
    record(page, rec, "К12 замена ПОСЛЕ правки анкеты", {"version_до": version_before,
                                                        "version_после": version_after})
    shot(page, rec, "К12-замена-после-правки")

    # 5. то же самое, но через кнопку «Новый расчёт» анкеты (без генерации)
    page.goto(f"{BASE}/plan?week={WEEK}", wait_until="networkidle")
    rec.events.append({"label": "К12 меню после неудачной замены",
                       "h1": page.locator("h1:visible").first.inner_text(),
                       "ревизия": page.locator("p.small.admin-only").nth(1).inner_text()
                       if page.locator("p.small.admin-only").count() > 1 else ""})


if __name__ == "__main__":
    bhelpers.run(scenario_replace_after_survey)