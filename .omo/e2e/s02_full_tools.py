"""Сценарий 2: меню на 7 дней при полном наборе инструментов; принятие; покупки; PDF."""
from __future__ import annotations

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parent))
from harness import BASE, OUT, Recorder, finish_survey, fresh_start, run


def select_all_tools(page) -> int:
    boxes = page.locator('input[name="available_tool_ids"]')
    total = boxes.count()
    for index in range(total):
        box = boxes.nth(index)
        if not box.is_checked():
            box.check()
    return total


def scenario_full_tools_week(page, rec: Recorder) -> None:
    page.goto(f"{BASE}/setup", wait_until="networkidle")
    total = select_all_tools(page)
    rec.events.append({"label": "выбрать все инструменты", "tool_checkboxes": total,
                       "checked": page.locator('input[name="available_tool_ids"]:checked').count()})
    page.click('button:has-text("Сохранить семью")')
    page.wait_for_load_state("networkidle")
    rec.step("семья со всеми инструментами", page)

    # Новый период, чтобы не смешивать с предыдущим сценарием.
    page.goto(f"{BASE}/?week=2026-W51", wait_until="networkidle")
    page.locator('#new-calculation button[type="submit"]').click()
    page.wait_for_load_state("networkidle")
    rec.step("шаг1", page)

    finish_survey(page, start=None, duration=7)
    rec.step("результат 7 дней", page)
    rec.screenshot(page, "результат-7-дней-все-инструменты")

    accept = page.locator('form[action="/accept"] button')
    if not accept.count():
        rec.events.append({"label": "меню снова не собралось", "body": page.locator("body").inner_text()[:3000]})
        return
    accept.first.click()
    page.wait_for_load_state("networkidle")
    rec.step("принятое меню", page)
    rec.screenshot(page, "принятое-меню")

    # Раскрыть рецепт первого дня
    first_details = page.locator('.meal-slot details').first
    first_details.locator("summary").first.click()
    page.wait_for_timeout(300)
    rec.events.append({"label": "рецепт раскрыт", "text": first_details.inner_text()[:1500]})
    rec.screenshot(page, "рецепт-раскрыт")

    # Порции
    portions = page.locator('.meal-slot details:has-text("Порции для семьи")').first
    if portions.count():
        portions.locator("summary").click()
        rec.events.append({"label": "порции", "text": portions.inner_text()[:1200]})

    # Список покупок
    page.click('a.btn:has-text("Список покупок")')
    page.wait_for_load_state("networkidle")
    rec.step("список покупок", page)
    rec.screenshot(page, "список-покупок")
    items = page.locator(".shopping-item")
    rec.events.append({"label": "позиции покупок", "count": items.count(),
                       "first": items.first.inner_text()[:400] if items.count() else None})

    # Отметить покупку
    first_form = page.locator("form.shopping-check").first
    first_form.locator('input[name="bought"]').check()
    first_form.locator("button").click()
    page.wait_for_load_state("networkidle")
    rec.events.append({"label": "покупка отмечена",
                       "checked": page.locator('input[name="bought"]:checked').count()})

    # Снять галочку
    checked_form = page.locator('form.shopping-check:has(input[name="bought"]:checked)').first
    checked_form.locator('input[name="bought"]').uncheck()
    checked_form.locator("button").click()
    page.wait_for_load_state("networkidle")
    rec.events.append({"label": "покупка снята",
                       "checked_after": page.locator('input[name="bought"]:checked').count()})

    # PDF из списка покупок
    with page.expect_download() as info:
        page.click('a:has-text("Скачать список PDF")')
    download = info.value
    target = OUT / "shopping.pdf"
    download.save_as(str(target))
    rec.events.append({"label": "PDF списка", "name": download.suggested_filename,
                       "bytes": target.stat().st_size})

    # PDF из меню
    page.goto(f"{BASE}/plan?week=2026-W51", wait_until="networkidle")
    with page.expect_download() as info2:
        page.click('a:has-text("Скачать PDF")')
    download2 = info2.value
    target2 = OUT / "menu.pdf"
    download2.save_as(str(target2))
    rec.events.append({"label": "PDF меню", "name": download2.suggested_filename,
                       "bytes": target2.stat().st_size})

    # Замена блюда
    page.goto(f"{BASE}/plan?week=2026-W51", wait_until="networkidle")
    replace = page.locator('details:has(summary:has-text("Заменить блюдо"))').first
    replace.locator("summary").click()
    options = replace.locator('select[name="recipe_id"] option')
    rec.events.append({"label": "варианты замены", "count": options.count(),
                       "sample": [options.nth(i).inner_text() for i in range(min(5, options.count()))]})
    rec.screenshot(page, "замена-блюда")


if __name__ == "__main__":
    run(scenario_full_tools_week)
