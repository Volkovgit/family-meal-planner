"""Проверка страницы ошибки: заголовок не должен быть «None»."""
from __future__ import annotations

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parent))
from alib import BASE, Recorder, run  # noqa: E402


def scenario_error_page(page, rec: Recorder) -> None:
    checks = []
    # 404 — неизвестная страница
    resp = page.goto(f"{BASE}/no-such-page", wait_until="networkidle")
    body = page.locator("main").inner_text()
    h1 = page.locator("h1").first.inner_text().strip()
    checks.append(("404", resp.status if resp else None, h1, body[:200].replace("\n", " | ")))
    # 400 — доменная ошибка (BadInputError: пустое имя продукта)
    resp = page.goto(f"{BASE}/catalog", wait_until="networkidle")
    page.locator('[data-mode-choice="admin"]').click()
    page.wait_for_timeout(100)
    add = page.locator("details").filter(has=page.locator("summary:text-is('Добавить: Ингредиенты')"))
    if add.count() and not add.first.get_attribute("open"):
        add.first.locator("summary").first.click()
        page.wait_for_timeout(60)
    form = page.locator('details:has(summary:text-is("Добавить: Ингредиенты")) form[action="/catalog/ingredient"]')
    form.locator('textarea[name="document"]').fill(
        '{"schema_version": 1, "id": 0, "name": "   ", "unit": "g", "department": "",'
        ' "aliases": [], "allergens": [], "composition_reviewed": false,'
        ' "purchase_policy": {"kind": "buy", "reason": null}, "nutrition_per_100g": null,'
        ' "density_g_per_ml": null, "grams_per_piece": null, "source_notes": null}')
    with page.expect_navigation(wait_until="networkidle"):
        form.locator('button[value="save"]').click()
    body = page.locator("main").inner_text()
    h1 = page.locator("h1").first.inner_text().strip()
    checks.append(("400 BadInputError", page.url, h1, body[:300].replace("\n", " | ")))
    # 409 — конфликт версий анкеты
    page.goto(f"{BASE}/survey?week=2030-W30", wait_until="networkidle")
    page.evaluate(
        "() => { const v = document.querySelector('input[name=version]'); v.value = '999'; }")
    page.click('button[name="action"][value="next"]')
    page.wait_for_load_state("networkidle")
    body = page.locator("main").inner_text()
    h1 = page.locator("h1").first.inner_text().strip()
    checks.append(("409", page.url, h1, body[:300].replace("\n", " | ")))
    for name, status, h1, body in checks:
        rec.check(f"error-page-{name}", h1 != "None",
                  f"HTTP {status}; H1 «{h1}»; текст: {body}")
        rec.shot(page, f"ошибка-{name}")


if __name__ == "__main__":
    run(scenario_error_page)
