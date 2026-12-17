"""Кейс 10b: ссылки «Черновик» в истории — открываются ли после принятия новой ревизии."""
from __future__ import annotations

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parent))
import bhelpers  # noqa: E402
from bhelpers import BASE, record, shot  # noqa: E402

WEEK = "2035-W06"


def scenario_history_drafts(page, rec) -> None:
    page.goto(f"{BASE}/", wait_until="networkidle")
    page.locator('[data-mode-choice="admin"]').click()
    page.goto(f"{BASE}/plan?week={WEEK}", wait_until="networkidle")
    details = page.locator("details.card.admin-only").first
    details.locator("summary").click()
    links = details.locator("ul li a")
    pairs = [(links.nth(i).inner_text(), links.nth(i).get_attribute("href"))
             for i in range(links.count())]
    rec.events.append({"label": "история снимков недели " + WEEK, "ссылки": pairs})
    shot(page, rec, "история-снимков-открыта")

    results = []
    for text, href in pairs:
        resp = page.goto(f"{BASE}{href}", wait_until="networkidle")
        results.append({
            "подпись": text, "href": href, "http": resp.status if resp else None,
            "h1": page.locator("h1:visible").first.inner_text(),
            "сообщение": page.locator(".notice.warn p").first.inner_text()
            if page.locator(".notice.warn p").count() else "",
        })
    rec.events.append({"label": "переходы по истории снимков", "результаты": results})
    shot(page, rec, "история-последний-переход")

    # пустые подписи продуктов в /setup
    page.goto(f"{BASE}/setup", wait_until="networkidle")
    empty = page.evaluate("""() => Array.from(document.querySelectorAll('input[name="excluded_ingredient_ids"], input[name="dislikes"]'))
        .filter(i => !i.closest('label').textContent.trim())
        .map(i => ({value: i.value, label: i.closest('label').outerHTML}))""")
    rec.events.append({"label": "продукты с пустой подписью (HTML)", "данные": empty[:4]})
    shot(page, rec, "setup-пустой-продукт-html")


if __name__ == "__main__":
    bhelpers.run(scenario_history_drafts)