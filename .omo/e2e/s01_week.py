"""Сценарий 1–2: первый запуск, настройка семьи, меню на 7 дней, принятие, покупки, PDF."""
from __future__ import annotations

import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parent))
from harness import BASE, OUT, Recorder, fill_family, finish_survey, fresh_start, new_week, run


def scenario_onboarding_and_week(page, rec: Recorder) -> None:
    # 1. Пустая главная страница
    page.goto(f"{BASE}/", wait_until="networkidle")
    rec.step("пустая главная", page)
    rec.screenshot(page, "пустая-главная")

    # 2. Переход в настройки семьи
    page.click('a.btn:has-text("Настроить семью")')
    page.wait_for_load_state("networkidle")
    rec.step("настройки семьи (пустые)", page)
    rec.screenshot(page, "настройки-пустые")

    # 3. Попытка сохранить пустую семью
    page.click('button:has-text("Сохранить семью")')
    page.wait_for_timeout(500)
    rec.events.append({
        "label": "валидация пустой формы",
        "invalid_count": page.evaluate("document.querySelectorAll(':invalid').length"),
        "first_invalid": page.evaluate(
            "() => { const el = document.querySelector(':invalid');"
            " return el ? (el.name || el.tagName) + ' :: ' + el.validationMessage : null; }"),
        "visible_errors": page.locator("body").inner_text()[:600],
    })
    rec.step("сохранение пустой семьи", page)
    rec.screenshot(page, "сохранение-пустой-семьи")

    # 4. Заполняем семью из 3 человек
    fill_family(page, [("Маша", "2000"), ("Петя", "2400"), ("Аня", "1800")],
                tools_preset="С духовкой", no_repeat="4")
    rec.screenshot(page, "семья-заполнена")
    page.click('button:has-text("Сохранить семью")')
    page.wait_for_load_state("networkidle")
    rec.step("после сохранения семьи", page)
    rec.screenshot(page, "главная-после-семьи")

    # 5. Новый расчёт
    page.locator('#new-calculation button[type="submit"]').click()
    page.wait_for_load_state("networkidle")
    rec.step("шаг 1 исключения", page)
    rec.screenshot(page, "шаг1")

    # 6. Проверка группового выбора: нажимаем категорию
    group = page.locator('[data-ingredient-group]').first
    group_label = group.inner_text()
    group.click()
    state_after_first = group.get_attribute("aria-pressed")
    state_text = group.inner_text()
    group.click()
    state_after_second = group.get_attribute("aria-pressed")
    rec.events.append({"label": "групповой чип", "group": group_label,
                       "after_first": state_after_first, "after_first_text": state_text,
                       "after_second": state_after_second})

    # 7. Исключаем один конкретный продукт через details
    details = page.locator("details").first
    details.locator("summary").click()
    first_checkbox = details.locator('input[type="checkbox"]').first
    excluded_name = first_checkbox.evaluate("el => el.parentElement.innerText.trim()")
    first_checkbox.check()
    rec.screenshot(page, "шаг1-исключён-продукт")

    page.click('button[name="action"][value="next"]')
    page.wait_for_load_state("networkidle")
    rec.step("шаг 2 желательные", page)
    rec.screenshot(page, "шаг2")

    # 8. Желательные: выбрать продукты из первой группы
    page.locator('[data-ingredient-group]').first.click()
    page.click('button[name="action"][value="next"]')
    page.wait_for_load_state("networkidle")
    rec.step("шаг 3 период", page)
    rec.screenshot(page, "шаг3")

    start = fresh_start()
    page.fill('[name="start_date"]', start.isoformat())
    page.select_option('[name="duration_days"]', "7")
    rec.screenshot(page, "шаг3-заполнен")

    # 9. Генерация
    page.click('button[name="action"][value="generate"]')
    page.wait_for_load_state("networkidle", timeout=90000)
    rec.step("результат генерации", page)
    rec.screenshot(page, "результат-7-дней")

    # 10. Принять меню, если возможно
    accept = page.locator('form[action="/accept"] button')
    if accept.count():
        accept.first.click()
        page.wait_for_load_state("networkidle")
        rec.step("принятое меню", page)
        rec.screenshot(page, "принятое-меню")
    else:
        rec.events.append({"label": "нет кнопки принятия", "body": page.locator("body").inner_text()[:3000]})
        return

    # 11. Список покупок
    page.click('a.btn:has-text("Список покупок")')
    page.wait_for_load_state("networkidle")
    rec.step("список покупок", page)
    rec.screenshot(page, "список-покупок")

    # 12. Отметить первый купленный продукт
    first_check = page.locator('form.shopping-check').first
    item_name = first_check.locator("..").inner_text()[:80]
    first_check.locator('input[name="bought"]').check()
    first_check.locator("button").click()
    page.wait_for_load_state("networkidle")
    checked = page.locator('input[name="bought"]:checked').count()
    rec.events.append({"label": "галочка покупки", "item": item_name, "checked_count": checked,
                       "body": page.locator("body").inner_text()[:3000]})
    rec.screenshot(page, "покупка-отмечена")

    # 13. PDF
    with page.expect_download() as download_info:
        page.click('a:has-text("Скачать список PDF")')
    download = download_info.value
    target = OUT / "shop-list.pdf"
    download.save_as(str(target))
    rec.events.append({"label": "PDF", "suggested": download.suggested_filename,
                       "size": target.stat().st_size if target.exists() else None})


if __name__ == "__main__":
    run(scenario_onboarding_and_week)
