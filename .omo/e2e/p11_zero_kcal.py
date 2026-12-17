"""Кейс 6c: рецепт с названием и 0 ккал — сохраняется ли и что видно в меню."""
from __future__ import annotations

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parent))
import bhelpers  # noqa: E402
from bhelpers import BASE, record, shot  # noqa: E402

TITLE = "Тестовый рецепт без калорий"


def scenario_zero_kcal(page, rec) -> None:
    page.goto(f"{BASE}/", wait_until="networkidle")
    page.locator('[data-mode-choice="admin"]').click()
    page.goto(f"{BASE}/catalog", wait_until="networkidle")

    add = page.locator('details').filter(
        has=page.locator('summary:text-is("Добавить: Карточки рецептов")')).first
    add.locator("summary").first.click()
    simple = add.locator('form[action="/catalog/recipe"]').first
    simple.locator('input[name="title_ru"]').fill(TITLE)
    simple.locator('textarea[name="steps"]').fill("Шаг один")
    simple.locator('input[name="base_servings"]').fill("2")
    simple.locator('input[name="kcal"]').fill("0")
    simple.locator('select[name="ingredient_id"]').first.select_option(index=1)
    simple.locator('input[name="quantity"]').first.fill("100")
    simple.locator('button[name="action"][value="approve"]').click()
    page.wait_for_load_state("networkidle")
    record(page, rec, "каталог: рецепт с 0 ккал отправлен на утверждение")
    shot(page, rec, "0-ккал-результат")
    body = page.locator("main").inner_text()
    lines = [ln for ln in body.splitlines() if TITLE in ln]
    rec.events.append({"label": "карточка в каталоге", "строки": lines})
    shot(page, rec, "0-ккал-каталог")

    # виден ли он в кандидатах
    page.goto(f"{BASE}/candidates?week=2031-W07", wait_until="networkidle")
    cand = page.locator("main").inner_text()
    rec.events.append({"label": "в кандидатах", "есть": TITLE in cand,
                       "счётчики": [ln for ln in cand.splitlines() if "Кандидатов" in ln]})
    shot(page, rec, "0-ккал-кандидаты")

    # пустое название: обход клиентской валидации через инъекцию значения
    page.goto(f"{BASE}/catalog", wait_until="networkidle")
    add2 = page.locator('details').filter(
        has=page.locator('summary:text-is("Добавить: Карточки рецептов")')).first
    add2.locator("summary").first.click()
    simple2 = add2.locator('form[action="/catalog/recipe"]').first
    simple2.locator('input[name="title_ru"]').evaluate("el => { el.required = false; el.value = '   '; }")
    simple2.locator('textarea[name="steps"]').fill("Шаг один")
    simple2.locator('input[name="base_servings"]').fill("2")
    simple2.locator('input[name="kcal"]').fill("350")
    simple2.locator('select[name="ingredient_id"]').first.select_option(index=1)
    simple2.locator('input[name="quantity"]').first.fill("100")
    simple2.locator('button[name="action"][value="approve"]').click()
    page.wait_for_load_state("networkidle")
    record(page, rec, "каталог: рецепт с названием из пробелов (required снят в DOM)")
    shot(page, rec, "пустое-название-результат")
    body2 = page.locator("main").inner_text()
    rec.events.append({"label": "карточки рецептов с пустой подписью",
                       "строки": [ln for ln in body2.splitlines() if ln.strip().startswith("#6")][:4]})


if __name__ == "__main__":
    bhelpers.run(scenario_zero_kcal)