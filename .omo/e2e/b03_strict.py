"""E2E-03 (строгая проверка): для выбранного приёма доступны только блюда этого приёма."""
from __future__ import annotations

import json
import sqlite3
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parent))
from alib import BASE, Recorder, run  # noqa: E402


def scenario_03_strict(page, rec: Recorder) -> None:
    conn = sqlite3.connect("file:.omo/e2e/accept2.db?mode=ro", uri=True)
    meal_types = {}
    for rid, raw in conn.execute("select id, document_json from recipes"):
        doc = json.loads(raw)
        if doc.get("status") == "approved":
            meal_types[str(rid)] = (doc.get("metadata") or {}).get("meal_types") or []
    page.goto(f"{BASE}/plan?id=49", wait_until="networkidle")
    details = page.locator("details").filter(has=page.locator('summary:text-is("Заменить блюдо")')).first
    if details.count():
        details.locator("summary").first.click()
        page.wait_for_timeout(80)
        details.locator("details").first.locator("summary").first.click()
        page.wait_for_timeout(60)
    for meal in ("zavtrak", "obed", "uzhin"):
        page.select_option('form[data-replace-form] select[name="meal"]', meal)
        page.wait_for_timeout(150)
        data = page.evaluate(
            """() => Array.from(document.querySelectorAll(
                   'form[data-replace-form] select[name=recipe_id] option')).map(o => ({
                   value: o.value, text: o.textContent.trim(), disabled: o.disabled,
                   hidden: o.hidden}))""")
        enabled = [o for o in data if not o["disabled"] and not o["hidden"]]
        wrong = [o for o in enabled if meal not in meal_types.get(o["value"], [])]
        rec.check(f"strict-{meal}", not wrong,
                  f"доступно: {len(enabled)}; блюд другого приёма: {len(wrong)}; "
                  f"примеры: {[o['text'][:35] for o in wrong[:4]]}")
        rec.shot(page, f"фильтр-{meal}")


if __name__ == "__main__":
    run(scenario_03_strict)
