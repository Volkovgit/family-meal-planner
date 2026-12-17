"""E2E-07: каталог не принимает пустые имена продукта/рецепта — понятная русская ошибка."""
from __future__ import annotations

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parent))
from alib import BASE, Recorder, run  # noqa: E402

BAD_INGREDIENT = """{
  "schema_version": 1,
  "id": 0,
  "name": "",
  "unit": "g",
  "department": "прочее",
  "aliases": [],
  "allergens": [],
  "composition_reviewed": false,
  "purchase_policy": {"kind": "buy", "reason": null},
  "nutrition_per_100g": null,
  "density_g_per_ml": null,
  "grams_per_piece": null,
  "source_notes": null
}"""


def scenario_07_catalog(page, rec: Recorder) -> None:
    page.goto(f"{BASE}/catalog", wait_until="networkidle")
    page.locator('[data-mode-choice="admin"]').click()
    page.wait_for_timeout(150)
    rec.step("каталог в режиме админ", page, body_limit=800)

    # 1) Продукт с пустым именем через блок «Добавить: Ингредиенты».
    add = page.locator("details").filter(has=page.locator("summary:text-is('Добавить: Ингредиенты')"))
    if add.count() and not add.first.get_attribute("open"):
        add.first.locator("summary").first.click()
        page.wait_for_timeout(80)
    form = page.locator('details:has(summary:text-is("Добавить: Ингредиенты")) form[action="/catalog/ingredient"]')
    form.locator('textarea[name="document"]').fill(BAD_INGREDIENT)
    with page.expect_navigation(wait_until="networkidle"):
        form.locator('button[value="save"]').click()
    status = (page.context.pages[0].url,)
    h1 = page.locator("h1").first.inner_text().strip()
    body = page.locator("main").inner_text()
    rec.step("пустое имя продукта", page, body_limit=1500)
    rec.shot(page, "пустое-имя-продукта")
    english = [w for w in ("validation error", "Traceback", "IntegrityError", "UNIQUE", "NOT NULL",
                           "Field required", "value_error") if w in body]
    rec.check("empty-ingredient", "пуст" in body.lower() and not english,
              f"HTTP: {page.url}; H1 «{h1}»; сообщение: "
              f"{[ln.strip() for ln in body.splitlines() if 'пуст' in ln.lower() or 'назв' in ln.lower() or 'имя' in ln.lower()][:3]}; "
              f"английские/технические слова: {english}")

    # 2) Рецепт с пустым названием (required снят, чтобы дойти до сервера).
    page.goto(f"{BASE}/catalog", wait_until="networkidle")
    page.locator('[data-mode-choice="admin"]').click()
    page.wait_for_timeout(120)
    add = page.locator("details").filter(has=page.locator("summary:text-is('Добавить: Карточки рецептов')"))
    if add.count() and not add.first.get_attribute("open"):
        add.first.locator("summary").first.click()
        page.wait_for_timeout(80)
    simple = page.locator('details:has(summary:text-is("Добавить: Карточки рецептов")) form[action="/catalog/recipe"]').first
    simple.locator('input[name="title_ru"]').evaluate("el => { el.required = false; el.value = '   '; }")
    simple.locator('textarea[name="steps"]').evaluate("el => { el.required = false; el.value = 'Шаг один'; }")
    simple.locator('input[name="base_servings"]').fill("2")
    simple.locator('input[name="kcal"]').fill("350")
    simple.locator('select[name="ingredient_id"]').first.select_option(index=1)
    simple.locator('input[name="quantity"]').first.fill("100")
    with page.expect_navigation(wait_until="networkidle"):
        simple.locator('button[value="approve"]').click()
    h1 = page.locator("h1").first.inner_text().strip()
    body = page.locator("main").inner_text()
    rec.step("пустое название рецепта", page, body_limit=1500)
    rec.shot(page, "пустое-название-рецепта")
    english = [w for w in ("validation error", "Traceback", "IntegrityError", "UNIQUE", "NOT NULL",
                           "Field required", "value_error") if w in body]
    rec.check("empty-recipe", ("назван" in body.lower() or "пуст" in body.lower()) and not english,
              f"HTTP: {page.url}; H1 «{h1}»; сообщение: "
              f"{[ln.strip() for ln in body.splitlines() if 'назв' in ln.lower() or 'пуст' in ln.lower() or 'имя' in ln.lower()][:3]}; "
              f"английские/технические слова: {english}")


if __name__ == "__main__":
    run(scenario_07_catalog)
