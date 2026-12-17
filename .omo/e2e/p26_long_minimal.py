"""Кейс 2b: 31 день в минимальных ограничениях (1 участник, no_repeat=2, все инструменты)."""
from __future__ import annotations

import json
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parent))
import bhelpers  # noqa: E402
from bhelpers import BASE, OUT, record, shot  # noqa: E402


def scenario_long_minimal(page, rec) -> None:
    page.goto(f"{BASE}/", wait_until="networkidle")
    page.locator('[data-mode-choice="admin"]').click()

    # 1 участник, все инструменты, no_repeat = 2, без ограничений
    page.goto(f"{BASE}/setup", wait_until="networkidle")
    rows = page.locator(".member-row")
    rec.events.append({"label": "участников до правки", "count": rows.count()})
    rows.nth(0).locator('[name="member_label"]').fill("Тест")
    rows.nth(0).locator('[name="member_kcal"]').fill("2000")
    for i in range(1, rows.count()):
        page.locator(".member-row").last.locator("[data-remove-member]").click()
    page.check('[name="restrictions_answer"][value="none"]')
    boxes = page.locator('input[name="available_tool_ids"]')
    for i in range(boxes.count()):
        if not boxes.nth(i).is_checked():
            boxes.nth(i).check()
    page.fill('[name="no_repeat_days"]', "2")
    page.click('button:has-text("Сохранить семью")')
    page.wait_for_load_state("networkidle")
    record(page, rec, "настройки: 1 участник, все инструменты, no_repeat=2")

    page.goto(f"{BASE}/?week=2036-06-01-P31", wait_until="networkidle")
    page.locator('#new-calculation button[type="submit"]').click()
    page.wait_for_load_state("networkidle")
    page.wait_for_selector('form[action^="/survey/"]')
    page.click('button[name="action"][value="next"]')
    page.wait_for_load_state("networkidle")
    page.click('button[name="action"][value="skip"]')
    page.wait_for_load_state("networkidle")
    page.fill('[name="start_date"]', "2036-06-01")
    page.select_option('[name="duration_days"]', "31")
    started = time.time()
    page.locator('button[name="action"][value="generate"]').click(timeout=300000)
    page.wait_for_load_state("networkidle", timeout=300000)
    elapsed = round(time.time() - started, 2)
    result = {"elapsed_s": elapsed, "url": page.url,
              "h1": page.locator("h1:visible").first.inner_text(),
              "статус": page.locator("p.status").first.inner_text()
              if page.locator("p.status").count() else "",
              "причины": [li.inner_text() for li in page.locator("section.card li.warn").all()][:4],
              "заполнено": page.locator("section[aria-label='Заполнение меню'] strong").first.inner_text()
              if page.locator("progress").count() else "",
              "кнопка_принятия": page.locator('form[action="/accept"] button').count()}
    record(page, rec, "КЕЙС 2b 31 день (минимальные ограничения)", result)
    shot(page, rec, "КЕЙС2b-31-день-минимум")
    (OUT / "long-minimal.json").write_text(json.dumps(result, ensure_ascii=False, indent=2),
                                           encoding="utf-8")


if __name__ == "__main__":
    bhelpers.run(scenario_long_minimal)