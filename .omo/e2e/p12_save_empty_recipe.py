"""Кейс 6d: пустой рецепт через «Сохранить» (без утверждения) — попадает ли в каталог."""
from __future__ import annotations

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parent))
import bhelpers  # noqa: E402
from bhelpers import BASE, record, shot  # noqa: E402


def scenario_save_empty_recipe(page, rec) -> None:
    page.goto(f"{BASE}/", wait_until="networkidle")
    page.locator('[data-mode-choice="admin"]').click()
    page.goto(f"{BASE}/catalog", wait_until="networkidle")

    add = page.locator('details').filter(
        has=page.locator('summary:text-is("Добавить: Карточки рецептов")')).first
    add.locator("summary").first.click()
    simple = add.locator('form[action="/catalog/recipe"]').first
    simple.locator('input[name="title_ru"]').evaluate("el => { el.required = false; el.value = '   '; }")
    simple.locator('textarea[name="steps"]').fill("Шаг один")
    simple.locator('input[name="base_servings"]').fill("2")
    simple.locator('input[name="kcal"]').fill("0")
    simple.locator('select[name="ingredient_id"]').first.select_option(index=1)
    simple.locator('input[name="quantity"]').first.fill("100")
    simple.locator('button[name="action"][value="save"]').click()
    page.wait_for_load_state("networkidle")
    record(page, rec, "каталог: пустой рецепт сохранён без утверждения")
    body = page.locator("main").inner_text()
    rec.events.append({"label": "пустые карточки рецептов",
                       "строки": [ln for ln in body.splitlines() if ln.strip().startswith("#61")][:4],
                       "есть_needs_review": "needs_review" in body})
    shot(page, rec, "пустой-рецепт-save")


if __name__ == "__main__":
    bhelpers.run(scenario_save_empty_recipe)