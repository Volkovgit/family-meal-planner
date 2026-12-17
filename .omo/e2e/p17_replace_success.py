"""Кейс 11b: подобрать успешную замену (совместимый тип, без нарушений) и принять её."""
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


def scenario_replace_success(page, rec) -> None:
    page.goto(f"{BASE}/", wait_until="networkidle")
    page.locator('[data-mode-choice="admin"]').click()
    page.goto(f"{BASE}/plan?week={WEEK}", wait_until="networkidle")
    current_titles = [page.locator("article.meal-slot .meal-title").nth(i).inner_text()
                      for i in range(page.locator("article.meal-slot .meal-title").count())]
    rec.events.append({"label": "КЕЙС 11b текущее меню", "блюда": current_titles})

    attempts = []
    succeeded = False
    for day, meal in [("6", "zavtrak"), ("5", "obed"), ("6", "uzhin"), ("4", "zavtrak")]:
        page.goto(f"{BASE}/plan?week={WEEK}", wait_until="networkidle")
        open_replace(page)
        form = page.locator('form[action="/replace"]')
        options = form.locator('select[name="recipe_id"] option')
        pairs = [(options.nth(i).get_attribute("value"), options.nth(i).inner_text())
                 for i in range(options.count())]
        usable = [(v, t) for v, t in pairs
                  if (meal in t.split("/")[-1]) and t.split(" ", 1)[1].split(" / ")[0] not in current_titles]
        for value, text in usable[:8]:
            page.goto(f"{BASE}/plan?week={WEEK}", wait_until="networkidle")
            open_replace(page)
            form = page.locator('form[action="/replace"]')
            form.locator('select[name="day"]').select_option(day)
            form.locator('select[name="meal"]').select_option(meal)
            form.locator('select[name="recipe_id"]').select_option(value)
            form.locator('button:has-text("Проверить замену")').click()
            page.wait_for_load_state("networkidle")
            status = page.locator("p.status").first.inner_text() if page.locator("p.status").count() else ""
            attempts.append({"day": day, "meal": meal, "recipe": text, "статус": status,
                             "url": page.url})
            if "проверено" in status:
                record(page, rec, "КЕЙС 11b предпросмотр успешной замены")
                shot(page, rec, "КЕЙС11b-предпросмотр")
                accept = page.locator('form[action="/accept"] button')
                rec.events.append({"label": "КЕЙС 11b кнопка принятия", "count": accept.count()})
                if accept.count():
                    accept.first.click()
                    page.wait_for_load_state("networkidle")
                    record(page, rec, "КЕЙС 11b замена принята")
                    shot(page, rec, "КЕЙС11b-принято")
                    rec.events.append({
                        "label": "КЕЙС 11b результат",
                        "url": page.url,
                        "слот": page.locator(
                            f'article[data-day="{day}"][data-meal="{meal}"] .meal-title').inner_text(),
                        "ревизия": page.locator("p.small.admin-only").nth(0).inner_text(),
                        "статус": page.locator("p.status").first.inner_text(),
                    })
                    succeeded = True
                break
        if succeeded:
            break
    rec.events.append({"label": "КЕЙС 11b попытки", "попытки": attempts[:12], "успех": succeeded})


if __name__ == "__main__":
    bhelpers.run(scenario_replace_success)