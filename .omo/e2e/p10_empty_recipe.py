"""Кейс 6b: рецепт без названия и с 0 ккал через простую форму каталога."""
from __future__ import annotations

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parent))
import bhelpers  # noqa: E402
from bhelpers import BASE, record, shot  # noqa: E402


def scenario_empty_recipe(page, rec) -> None:
    page.goto(f"{BASE}/", wait_until="networkidle")
    page.locator('[data-mode-choice="admin"]').click()
    page.goto(f"{BASE}/catalog", wait_until="networkidle")

    add = page.locator('details').filter(has=page.locator('summary:text-is("Добавить: Карточки рецептов")')).first
    add.locator("summary").first.click()
    simple = add.locator('form[action="/catalog/recipe"]').first
    simple.locator('input[name="title_ru"]').fill("")
    simple.locator('textarea[name="steps"]').fill("Шаг один")
    simple.locator('input[name="base_servings"]').fill("2")
    simple.locator('input[name="kcal"]').fill("0")
    simple.locator('select[name="ingredient_id"]').first.select_option(index=1)
    simple.locator('input[name="quantity"]').first.fill("100")
    rec.events.append({"label": "поля формы рецепта заполнены (название пустое, 0 ккал)"})
    shot(page, rec, "рецепт-пустое-название-форма")

    # принудительная отправка кнопкой «Добавить и утвердить»
    simple.locator('button[name="action"][value="approve"]').click()
    page.wait_for_load_state("networkidle")
    record(page, rec, "результат: рецепт без названия, 0 ккал")
    shot(page, rec, "рецепт-пустое-название-результат")

    body = page.locator("main").inner_text()
    rec.events.append({"label": "карточки с пустым названием в каталоге",
                       "строки": [ln for ln in body.splitlines() if ln.strip().startswith("#6")][:6]})
    shot(page, rec, "каталог-после-пустого-рецепта")

    page.goto(f"{BASE}/candidates?week=2031-W07", wait_until="networkidle")
    record(page, rec, "кандидаты: виден ли пустой рецепт")
    shot(page, rec, "кандидаты-пустой-рецепт")


if __name__ == "__main__":
    bhelpers.run(scenario_empty_recipe)