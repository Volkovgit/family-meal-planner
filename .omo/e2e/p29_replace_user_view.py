"""Кейс 3c: что видит обычный пользователь в списке замены (англ. коды приёмов, #id)."""
from __future__ import annotations

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parent))
import bhelpers  # noqa: E402
from bhelpers import BASE, record, shot  # noqa: E402

WEEK = "2035-W06"


def scenario_replace_user_view(page, rec) -> None:
    page.context.clear_cookies()
    page.goto(f"{BASE}/plan?week={WEEK}", wait_until="networkidle")
    mode = page.evaluate("() => document.documentElement.dataset.mode")
    rec.events.append({"label": "режим интерфейса (без cookie)", "mode": mode})

    page.evaluate("""() => {
        for (const d of document.querySelectorAll('details')) {
            const s = d.querySelector(':scope > summary');
            if (s && (s.textContent.includes('Заменить блюдо') || s.textContent.includes('Изменить порции'))) d.open = true;
        }
    }""")
    form = page.locator('form[action="/replace"]')
    rec.events.append({"label": "форма замены видна пользователю", "count": form.count()})
    options = form.locator('select[name="recipe_id"] option')
    texts = [options.nth(i).inner_text() for i in range(min(options.count(), 6))]
    rec.events.append({"label": "КЕЙС 3c варианты в списке замены (user)", "примеры": texts,
                       "всего": options.count()})
    meals = form.locator('select[name="meal"] option')
    rec.events.append({"label": "КЕЙС 3c подписи приёмов", "значения":
                       [meals.nth(i).get_attribute("value") + " -> " + meals.nth(i).inner_text()
                        for i in range(meals.count())]})
    shot(page, rec, "КЕЙС3c-замена-в-режиме-пользователя")

    # принятое меню id=11 (теперь superseded) — что пишет страница
    page.goto(f"{BASE}/plan?id=11", wait_until="networkidle")
    record(page, rec, "КЕЙС 10d архивное принятое меню по id")
    shot(page, rec, "КЕЙС10d-архивное-меню")


if __name__ == "__main__":
    bhelpers.run(scenario_replace_user_view)