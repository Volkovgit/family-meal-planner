"""Кейс 6 (уточнение): что именно блокирует пустые значения — браузер или сервер."""
from __future__ import annotations

import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parent))
import bhelpers  # noqa: E402
from bhelpers import BASE, record, shot  # noqa: E402


def scenario_empty_precise(page, rec) -> None:
    page.goto(f"{BASE}/", wait_until="networkidle")
    page.locator('[data-mode-choice="admin"]').click()

    # --- setup: пустое имя — отправляем принудительно (обход клиентской валидации)
    page.goto(f"{BASE}/setup", wait_until="networkidle")
    rows = page.locator(".member-row").count()
    page.click("#add-member")
    row = page.locator(".member-row").nth(rows)
    row.locator('[name="member_kcal"]').fill("1800")
    # native validation
    validation = page.evaluate("""() => {
        const form = document.querySelector('form[action="/setup"]');
        const bad = Array.from(form.querySelectorAll('input')).filter(i => !i.checkValidity());
        return bad.map(i => ({name: i.name, message: i.validationMessage, required: i.required}));
    }""")
    rec.events.append({"label": "setup: невалидные поля до отправки", "поля": validation})
    # отправка через submit() формы (без интерактивных проверок)
    page.evaluate("""() => document.querySelector('form[action="/setup"]').submit()""")
    page.wait_for_load_state("networkidle")
    record(page, rec, "setup: принудительная отправка пустого имени")
    shot(page, rec, "setup-пустое-имя-принудительно")

    # убираем лишнюю строку, если она сохранилась
    page.goto(f"{BASE}/setup", wait_until="networkidle")
    while page.locator(".member-row").count() > 2:
        page.locator(".member-row").last.locator("[data-remove-member]").click()
    page.click('button:has-text("Сохранить семью")')
    page.wait_for_load_state("networkidle")

    # --- каталог: ингредиент с именем из пробела (свежее воспроизведение)
    page.goto(f"{BASE}/catalog", wait_until="networkidle")
    add_ing = page.locator('details:has(summary:has-text("Добавить: Ингредиенты"))')
    add_ing.locator("summary").click()
    textarea = add_ing.locator('textarea[name="document"]')
    doc = json.loads(textarea.input_value())
    doc["id"] = 9100
    doc["name"] = " "
    textarea.fill(json.dumps(doc, ensure_ascii=False))
    add_ing.locator('button[name="action"][value="save"]').click()
    page.wait_for_load_state("networkidle")
    record(page, rec, "каталог: ингредиент с именем-пробелом")
    body = page.locator("main").inner_text()
    rec.events.append({"label": "каталог: пустые summary", "пусто":
                       [ln for ln in body.splitlines() if ln.strip().startswith("#21")][:5]})
    shot(page, rec, "каталог-имя-пробел")

    # видно ли в выборе продуктов на /setup
    page.goto(f"{BASE}/setup", wait_until="networkidle")
    empties = page.evaluate("""() => Array.from(document.querySelectorAll('input[name="excluded_ingredient_ids"]'))
        .filter(i => i.closest('label').textContent.trim() === '').map(i => i.value)""")
    rec.events.append({"label": "setup: продукты с пустой подписью", "значения": empties})
    shot(page, rec, "setup-пустой-продукт")

    # --- каталог: рецепт без названия и 0 ккал через простую форму
    page.goto(f"{BASE}/catalog", wait_until="networkidle")
    add_recipe = page.locator('details:has(summary:has-text("Добавить: Карточки рецептов"))')
    add_recipe.locator("summary").click()
    simple = add_recipe.locator('form[action="/catalog/recipe"]').first
    simple.locator('input[name="title_ru"]').fill("")
    simple.locator('textarea[name="steps"]').fill("Шаг один")
    simple.locator('input[name="base_servings"]').fill("2")
    simple.locator('input[name="kcal"]').fill("0")
    simple.locator('select[name="ingredient_id"]').first.select_option(index=1)
    simple.locator('input[name="quantity"]').first.fill("100")
    validation = simple.evaluate("""f => Array.from(f.querySelectorAll('input,textarea'))
        .filter(i => !i.checkValidity()).map(i => ({name: i.name, message: i.validationMessage}))""")
    rec.events.append({"label": "каталог: невалидные поля формы рецепта", "поля": validation})
    simple.locator('button[name="action"][value="approve"]').click()
    page.wait_for_load_state("networkidle")
    record(page, rec, "каталог: рецепт без названия 0 ккал — результат")
    shot(page, rec, "каталог-рецепт-без-названия")

    page.goto(f"{BASE}/candidates?week=2031-W07", wait_until="networkidle")
    record(page, rec, "кандидаты после добавления пустого рецепта")
    shot(page, rec, "кандидаты-после-пустого-рецепта")


if __name__ == "__main__":
    bhelpers.run(scenario_empty_precise)