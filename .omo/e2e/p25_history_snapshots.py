"""Кейс 10c: «История снимков» — подписи ревизий и переходы по ним после нового принятия."""
from __future__ import annotations

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parent))
import bhelpers  # noqa: E402
from bhelpers import BASE, record, shot  # noqa: E402

WEEK = "2031-W07"


def scenario_history_snapshots(page, rec) -> None:
    page.goto(f"{BASE}/", wait_until="networkidle")
    page.locator('[data-mode-choice="admin"]').click()
    page.goto(f"{BASE}/plan?week={WEEK}", wait_until="networkidle")

    details = page.locator("details").filter(has_text="История снимков").first
    rec.events.append({"label": "блок истории найден", "count": details.count()})
    details.locator("summary").first.click()
    items = details.locator("ul li")
    entries = []
    for i in range(items.count()):
        link = items.nth(i).locator("a")
        entries.append({"текст": items.nth(i).inner_text(), "href": link.get_attribute("href")})
    rec.events.append({"label": "КЕЙС 10c история снимков", "записи": entries})
    shot(page, rec, "КЕЙС10c-история-снимков")

    results = []
    for entry in entries:
        resp = page.goto(f"{BASE}{entry['href']}", wait_until="networkidle")
        results.append({
            "запись": entry["текст"], "href": entry["href"],
            "http": resp.status if resp else None,
            "h1": page.locator("h1:visible").first.inner_text(),
            "сообщение": page.locator(".notice.warn p").first.inner_text()
            if page.locator(".notice.warn p").count() else "",
        })
        page.goto(f"{BASE}/plan?week={WEEK}", wait_until="networkidle")
    rec.events.append({"label": "КЕЙС 10c переходы", "результаты": results})
    shot(page, rec, "КЕЙС10c-последний-переход")


if __name__ == "__main__":
    bhelpers.run(scenario_history_snapshots)