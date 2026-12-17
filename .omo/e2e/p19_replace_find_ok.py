"""Кейс 11d: замена с порциями внутри правил — найти пару, которая проходит проверку."""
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
            if (s && (s.textContent.includes('Заменить блюдо') || s.textContent.includes('Изменить порции'))) d.open = true;
        }
    }""")


def scenario_replace_find_ok(page, rec) -> None:
    page.goto(f"{BASE}/", wait_until="networkidle")
    page.locator('[data-mode-choice="admin"]').click()

    attempts = []
    found = None
    for day in ("4", "5", "6"):
        for meal in ("zavtrak", "obed", "uzhin"):
            for recipe_id in ("#2", "#22", "#23", "#25"):
                page.goto(f"{BASE}/plan?week={WEEK}", wait_until="networkidle")
                open_replace(page)
                form = page.locator('form[action="/replace"]')
                options = form.locator('select[name="recipe_id"] option')
                target = None
                for i in range(options.count()):
                    if options.nth(i).inner_text().startswith(recipe_id + " "):
                        target = options.nth(i).get_attribute("value")
                        break
                if target is None:
                    continue
                form.locator('select[name="day"]').select_option(day)
                form.locator('select[name="meal"]').select_option(meal)
                form.locator('select[name="recipe_id"]').select_option(target)
                inputs = form.locator('input[name^="servings_"]')
                for i in range(inputs.count()):
                    inputs.nth(i).fill("2")
                form.locator('button:has-text("Проверить замену")').click()
                page.wait_for_load_state("networkidle")
                status = page.locator("p.status").first.inner_text() if page.locator("p.status").count() else ""
                reasons = [li.inner_text() for li in page.locator("section.card li.warn").all()][:3]
                attempts.append({"day": day, "meal": meal, "recipe": recipe_id,
                                 "статус": status, "причины": reasons})
                if "проверено" in status:
                    found = (day, meal, recipe_id)
                    record(page, rec, "КЕЙС 11d найдена принимаемая замена")
                    shot(page, rec, "КЕЙС11d-предпросмотр")
                    accept = page.locator('form[action="/accept"] button')
                    rec.events.append({"label": "КЕЙС 11d кнопка принятия", "count": accept.count()})
                    if accept.count():
                        accept.first.click()
                        page.wait_for_load_state("networkidle")
                        record(page, rec, "КЕЙС 11d принято")
                        shot(page, rec, "КЕЙС11d-принято")
                        rec.events.append({
                            "label": "КЕЙС 11d итог", "url": page.url,
                            "слот": page.locator(
                                f'article[data-day="{day}"][data-meal="{meal}"] .meal-title').inner_text(),
                            "статус": page.locator("p.status").first.inner_text(),
                            "ревизия": page.locator("p.small.admin-only").nth(1).inner_text()
                            if page.locator("p.small.admin-only").count() > 1 else "",
                        })
                    break
            if found:
                break
        if found:
            break
    rec.events.append({"label": "КЕЙС 11d попытки (всего)", "всего": len(attempts),
                       "примеры": attempts[:10], "успех": found})


if __name__ == "__main__":
    bhelpers.run(scenario_replace_find_ok)