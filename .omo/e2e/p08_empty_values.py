"""Кейс 6: пустые значения в /setup и в админ-каталоге (ингредиент без имени, рецепт без названия и 0 ккал)."""
from __future__ import annotations

import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parent))
import bhelpers  # noqa: E402
from bhelpers import BASE, record, shot  # noqa: E402


def scenario_empty_values(page, rec) -> None:
    page.goto(f"{BASE}/", wait_until="networkidle")
    page.locator('[data-mode-choice="admin"]').click()

    # ---------- setup: пустое имя при заполненной калорийности
    page.goto(f"{BASE}/setup", wait_until="networkidle")
    rows_before = page.locator(".member-row").count()
    page.click("#add-member")
    new_row = page.locator(".member-row").nth(rows_before)
    new_row.locator('[name="member_label"]').fill("")
    new_row.locator('[name="member_kcal"]').fill("1800")
    page.click('button:has-text("Сохранить семью")')
    page.wait_for_load_state("networkidle")
    record(page, rec, "setup: участник без имени", {"row_count": rows_before})
    shot(page, rec, "setup-пустое-имя")
    # повторяем с пустым kcal
    page.goto(f"{BASE}/setup", wait_until="networkidle")
    if page.locator(".member-row").count() > 2:
        page.locator(".member-row").last.locator('[data-remove-member]').click()
    count = page.locator(".member-row").count()
    page.click("#add-member")
    row2 = page.locator(".member-row").nth(count)
    row2.locator('[name="member_label"]').fill("Петя")
    row2.locator('[name="member_kcal"]').fill("")
    page.click('button:has-text("Сохранить семью")')
    page.wait_for_load_state("networkidle")
    record(page, rec, "setup: участник без калорий")
    shot(page, rec, "setup-без-калорий")
    page.goto(f"{BASE}/setup", wait_until="networkidle")
    if page.locator(".member-row").count() > 2:
        page.locator(".member-row").last.locator('[data-remove-member]').click()
        page.click('button:has-text("Сохранить семью")')
        page.wait_for_load_state("networkidle")

    # ---------- каталог: ингредиент с пустым именем
    page.goto(f"{BASE}/catalog", wait_until="networkidle")
    rec.events.append({"label": "каталог загружен", "title": page.title()})
    add_ing = page.locator('details:has(summary:has-text("Добавить: Ингредиенты"))')
    add_ing.locator("summary").click()
    textarea = add_ing.locator('textarea[name="document"]')
    raw = textarea.input_value()
    doc = json.loads(raw)
    doc["name"] = ""
    doc["id"] = 9001
    textarea.fill(json.dumps(doc, ensure_ascii=False, indent=2))
    add_ing.locator('button[name="action"][value="save"]').click()
    page.wait_for_load_state("networkidle")
    record(page, rec, "каталог: ингредиент с пустым именем", {"name": ""})
    shot(page, rec, "каталог-ингредиент-без-имени")

    # ---------- каталог: рецепт с пустым названием и 0 ккал
    add_recipe = page.locator('details:has(summary:has-text("Добавить: Карточки рецептов"))')
    add_recipe.locator("summary").click()
    simple = add_recipe.locator('form[action="/catalog/recipe"]').first
    simple.locator('input[name="title_ru"]').fill("")
    simple.locator('textarea[name="steps"]').fill("Шаг один")
    simple.locator('input[name="base_servings"]').fill("2")
    simple.locator('input[name="kcal"]').fill("0")
    ing = simple.locator('select[name="ingredient_id"]').first
    options = ing.locator("option")
    rec.events.append({"label": "вариантов продукта в форме рецепта", "count": options.count(),
                       "первый": options.nth(1).inner_text() if options.count() > 1 else ""})
    ing.select_option(index=1)
    simple.locator('input[name="quantity"]').first.fill("100")
    simple.locator('button[name="action"][value="approve"]').click()
    page.wait_for_load_state("networkidle")
    record(page, rec, "каталог: рецепт без названия и 0 ккал (утвердить)")
    shot(page, rec, "каталог-рецепт-пустой")

    # как выглядит в каталоге и в списке доступных рецептов
    body = page.locator("main").inner_text()
    rec.events.append({"label": "каталог: есть ли карточка с пустым названием",
                       "строки": [ln for ln in body.splitlines() if ln.strip().startswith("#")][:5]})
    page.goto(f"{BASE}/candidates?week=2031-W07", wait_until="networkidle")
    record(page, rec, "кандидаты после пустого рецепта")
    shot(page, rec, "кандидаты-после-пустого-рецепта")


if __name__ == "__main__":
    bhelpers.run(scenario_empty_values)