"""Кейс 6e: 0 ккал через обычную форму «Добавить рецепт» (без DOM-хаков)."""
from __future__ import annotations

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parent))
import bhelpers  # noqa: E402
from bhelpers import BASE, record, shot  # noqa: E402

TITLE = "Нулевой рецепт UI"


def scenario_zero_kcal_save(page, rec) -> None:
    page.goto(f"{BASE}/", wait_until="networkidle")
    page.locator('[data-mode-choice="admin"]').click()
    page.goto(f"{BASE}/catalog", wait_until="networkidle")

    add = page.locator('details').filter(
        has=page.locator('summary:text-is("Добавить: Карточки рецептов")')).first
    add.locator("summary").first.click()
    form = add.locator('form[action="/catalog/recipe"]').first
    form.locator('input[name="title_ru"]').fill(TITLE)
    form.locator('textarea[name="steps"]').fill("Смешать и подать.")
    form.locator('input[name="base_servings"]').fill("1")
    form.locator('input[name="kcal"]').fill("0")
    form.locator('select[name="ingredient_id"]').first.select_option(index=1)
    form.locator('input[name="quantity"]').first.fill("50")
    form.locator('button[name="action"][value="save"]').click()
    page.wait_for_load_state("networkidle")
    record(page, rec, "КЕЙС 6e рецепт 0 ккал сохранён обычной кнопкой")
    body = page.locator("main").inner_text()
    rec.events.append({"label": "КЕЙС 6e карточка в каталоге",
                       "строки": [ln for ln in body.splitlines() if TITLE in ln]})
    shot(page, rec, "КЕЙС6e-0ккал-save")

    page.goto(f"{BASE}/candidates?week=2031-W07", wait_until="networkidle")
    cand = page.locator("main").inner_text()
    rec.events.append({"label": "КЕЙС 6e рецепт в кандидатах", "есть": TITLE in cand})


if __name__ == "__main__":
    bhelpers.run(scenario_zero_kcal_save)