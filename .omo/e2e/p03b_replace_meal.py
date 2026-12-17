"""Кейс 3 (на свежей неделе): замена блюда на рецепт другого приёма пищи."""
from __future__ import annotations

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parent))
import bhelpers  # noqa: E402
from bhelpers import BASE, record, shot  # noqa: E402

WEEK = "2031-W07"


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
    record(page, rec, "принятое меню")
    open_replace(page)

    form = page.locator('form[action="/replace"]')
    options = form.locator('select[name="recipe_id"] option')
    pairs = [(options.nth(i).get_attribute("value"), options.nth(i).inner_text())
             for i in range(options.count())]
    rec.events.append({
        "label": "список замены: все варианты",
        "total": len(pairs),
        "тексты": [t for _v, t in pairs],
        "только_обед_ужин": [t for _v, t in pairs if t.strip().endswith("/ obed, uzhin")],
        "только_завтрак": [t for _v, t in pairs if t.strip().endswith("/ zavtrak")],
    })
    shot(page, rec, "форма-замены-открыта")

    lunch_only = next((v for v, t in pairs if t.strip().endswith("/ obed, uzhin")), None)
    breakfast_only = next((v for v, t in pairs if t.strip().endswith("/ zavtrak")), None)

    # A: завтрак ← обеденный рецепт
    form.locator('select[name="day"]').select_option("0")
    form.locator('select[name="meal"]').select_option("zavtrak")
    form.locator('select[name="recipe_id"]').select_option(lunch_only)
    form.locator('button:has-text("Проверить замену")').click()
    page.wait_for_load_state("networkidle")
    record(page, rec, "A: замена завтрака на обеденный рецепт", {"recipe_id": lunch_only})
    shot(page, rec, "A-замена-завтрак-обеденным")
    accept = page.locator('form[action="/accept"] button')
    rec.events.append({"label": "A: кнопка принятия", "count": accept.count()})

    # B: ужин ← завтрачный рецепт
    page.goto(f"{BASE}/plan?week={WEEK}", wait_until="networkidle")
    open_replace(page)
    form = page.locator('form[action="/replace"]')
    form.locator('select[name="day"]').select_option("0")
    form.locator('select[name="meal"]').select_option("uzhin")
    form.locator('select[name="recipe_id"]').select_option(breakfast_only)
    form.locator('button:has-text("Проверить замену")').click()
    page.wait_for_load_state("networkidle")
    record(page, rec, "B: замена ужина на завтрачный рецепт", {"recipe_id": breakfast_only})
    shot(page, rec, "B-замена-ужин-завтрачным")
    accept_b = page.locator('form[action="/accept"] button')
    rec.events.append({"label": "B: кнопка принятия", "count": accept_b.count()})
    if accept_b.count():
        accept_b.first.click()
        page.wait_for_load_state("networkidle")
        record(page, rec, "B: попытка принять")
        shot(page, rec, "B-попытка-принять")

    # C: контроль — совместимая замена (завтрак ← завтрачный рецепт)
    page.goto(f"{BASE}/plan?week={WEEK}", wait_until="networkidle")
    open_replace(page)
    form = page.locator('form[action="/replace"]')
    form.locator('select[name="day"]').select_option("1")
    form.locator('select[name="meal"]').select_option("zavtrak")
    current = form.locator('select[name="recipe_id"] option').first.get_attribute("value")
    form.locator('select[name="recipe_id"]').select_option(current)
    form.locator('button:has-text("Проверить замену")').click()
    page.wait_for_load_state("networkidle")
    record(page, rec, "C: контрольная совместимая замена")
    shot(page, rec, "C-контрольная-замена")


if __name__ == "__main__":
    bhelpers.run(scenario_replace_meal_type)
