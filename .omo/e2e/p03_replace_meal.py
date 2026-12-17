"""Кейс 3: замена ужина на рецепт «только завтрак» и наоборот — что видит пользователь."""
from __future__ import annotations

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parent))
import bhelpers  # noqa: E402
from bhelpers import BASE, record, shot  # noqa: E402

WEEK = "2027-W03"


def open_replace(page) -> None:
    page.evaluate("""() => {
        for (const d of document.querySelectorAll('details')) {
            const s = d.querySelector(':scope > summary');
            if (s && s.textContent.includes('Заменить блюдо')) d.open = true;
        }
    }""")


def scenario_replace_meal_type(page, rec) -> None:
    page.goto(f"{BASE}/", wait_until="networkidle")
    page.locator('[data-mode-choice="admin"]').click()
    page.goto(f"{BASE}/plan?week={WEEK}", wait_until="networkidle")
    record(page, rec, "принятое меню 2027-W03")
    shot(page, rec, "меню-исходное")

    open_replace(page)
    form = page.locator('form[action="/replace"]')
    options = form.locator('select[name="recipe_id"] option')
    pairs = [(options.nth(i).get_attribute("value"), options.nth(i).inner_text())
             for i in range(options.count())]
    rec.events.append({"label": "варианты замены", "total": len(pairs),
                       "опции": [{"id": v, "текст": t} for v, t in pairs]})

    # 1) заменить ЗАВТРАК днём 0 на рецепт, который доступен только для обеда/ужина
    lunch_only = next((v for v, t in pairs if "/ obed, uzhin" in t), None)
    rec.events.append({"label": "выбран обеденный рецепт для завтрака", "recipe": lunch_only})
    form.locator('select[name="day"]').select_option("0")
    form.locator('select[name="meal"]').select_option("zavtrak")
    form.locator('select[name="recipe_id"]').select_option(lunch_only)
    form.locator('button:has-text("Проверить замену")').click()
    page.wait_for_load_state("networkidle")
    record(page, rec, "замена завтрака на обеденный рецепт")
    shot(page, rec, "замена-завтрак-обеденным")

    # 2) обратный случай: ужин → рецепт только для завтрака
    page.goto(f"{BASE}/plan?week={WEEK}", wait_until="networkidle")
    open_replace(page)
    form = page.locator('form[action="/replace"]')
    options = form.locator('select[name="recipe_id"] option')
    breakfast_only = None
    for i in range(options.count()):
        txt = options.nth(i).inner_text()
        if "/ zavtrak" in txt:
            breakfast_only = options.nth(i).get_attribute("value")
            rec.events.append({"label": "завтрачный рецепт", "text": txt})
            break
    form.locator('select[name="day"]').select_option("0")
    form.locator('select[name="meal"]').select_option("uzhin")
    form.locator('select[name="recipe_id"]').select_option(breakfast_only)
    form.locator('button:has-text("Проверить замену")').click()
    page.wait_for_load_state("networkidle")
    record(page, rec, "замена ужина на завтрачный рецепт")
    shot(page, rec, "замена-ужин-завтрачным")
    accept = page.locator('form[action="/accept"] button')
    rec.events.append({"label": "кнопка принятия после несовместимой замены", "count": accept.count()})
    if accept.count():
        accept.first.click()
        page.wait_for_load_state("networkidle")
        record(page, rec, "попытка принять несовместимую замену")
        shot(page, rec, "принятие-несовместимой")


if __name__ == "__main__":
    bhelpers.run(scenario_replace_meal_type)
