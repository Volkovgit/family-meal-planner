"""Сценарий 3: полный happy path при готовом каталоге (2 персоны, все инструменты)."""
from __future__ import annotations

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parent))
from harness import BASE, OUT, Recorder, finish_survey, run


def login_admin(page) -> None:
    page.locator('[data-mode-choice="admin"]').click()


def scenario_happy_path(page, rec: Recorder) -> None:
    page.goto(f"{BASE}/setup", wait_until="networkidle")
    login_admin(page)
    # Два участника
    rows = page.locator(".member-row")
    page.locator(".member-row").nth(0).locator('[name="member_label"]').fill("Аня")
    page.locator(".member-row").nth(0).locator('[name="member_kcal"]').fill("1400")
    if rows.count() < 2:
        page.click("#add-member")
    page.locator(".member-row").nth(1).locator('[name="member_label"]').fill("Мама")
    page.locator(".member-row").nth(1).locator('[name="member_kcal"]').fill("1600")
    page.check('[name="restrictions_answer"][value="none"]')
    for index in range(page.locator('input[name="available_tool_ids"]').count()):
        box = page.locator('input[name="available_tool_ids"]').nth(index)
        if not box.is_checked():
            box.check()
    page.fill('[name="no_repeat_days"]', "2")
    page.click('button:has-text("Сохранить семью")')
    page.wait_for_load_state("networkidle")
    rec.step("семья сохранена", page)

    page.goto(f"{BASE}/?week=2027-W03", wait_until="networkidle")
    page.locator('#new-calculation button[type="submit"]').click()
    page.wait_for_load_state("networkidle")
    finish_survey(page, start=None, duration=7)
    rec.step("результат", page)
    rec.screenshot(page, "happy-результат")

    accept = page.locator('form[action="/accept"] button')
    if not accept.count():
        rec.events.append({"label": "меню не собрано", "body": page.locator("body").inner_text()[:4000]})
        page.goto(f"{BASE}/candidates?week=2027-W03", wait_until="networkidle")
        rec.step("кандидаты", page)
        rec.screenshot(page, "happy-кандидаты")
        return
    accept.first.click()
    page.wait_for_load_state("networkidle")
    rec.step("принятое меню", page)
    rec.screenshot(page, "happy-меню")

    # раскрыть рецепт и порции
    for summary in page.locator('.meal-slot details summary').all()[:2]:
        summary.click()
    page.wait_for_timeout(300)
    rec.events.append({"label": "раскрытые рецепты", "text": page.locator(".week-grid").inner_text()[:2500]})
    rec.screenshot(page, "happy-рецепт-раскрыт")

    # прогресс/калории
    rec.events.append({"label": "прогресс меню",
                       "text": page.locator('section[aria-label="Заполнение меню"]').inner_text()})

    # калории по дням (админ)
    calories = page.locator('details:has(summary:has-text("Калории по дням"))')
    if calories.count():
        calories.first.locator("summary").click()
        rec.events.append({"label": "калории по дням", "text": calories.first.inner_text()[:3000]})

    # замена блюда
    replace = page.locator('details:has(> summary:has-text("Заменить блюдо"))').first
    replace.locator("> summary").click()
    select = replace.locator('select[name="recipe_id"]')
    options = select.locator("option")
    rec.events.append({"label": "замена: варианты", "count": options.count(),
                       "first": [options.nth(i).inner_text() for i in range(min(6, options.count()))]})
    # пробуем выбрать другой вариант
    if options.count() > 1:
        select.select_option(index=1)
    replace.locator("button:has-text('Проверить замену')").click()
    page.wait_for_load_state("networkidle")
    rec.step("результат замены", page)
    rec.screenshot(page, "happy-замена")

    # вернуться к принятому меню
    page.goto(f"{BASE}/plan?week=2027-W03", wait_until="networkidle")
    rec.step("принятое меню неизменно", page)

    # покупки
    page.goto(f"{BASE}/shopping?week=2027-W03", wait_until="networkidle")
    rec.step("покупки", page)
    rec.screenshot(page, "happy-покупки")
    rec.events.append({"label": "позиций", "count": page.locator(".shopping-item").count()})

    # PDF
    with page.expect_download() as info:
        page.click('a:has-text("Скачать список PDF")')
    d = info.value
    target = OUT / "happy-shopping.pdf"
    d.save_as(str(target))
    rec.events.append({"label": "PDF", "name": d.suggested_filename, "bytes": target.stat().st_size})


if __name__ == "__main__":
    run(scenario_happy_path)
