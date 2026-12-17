"""Кейс 1: пресеты кухонной техники на /setup и их влияние на генерацию."""
from __future__ import annotations

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parent))
import bhelpers  # noqa: E402
from bhelpers import BASE, finish_survey, open_week, record, shot  # noqa: E402

WEEKS = {"Базовая кухня": "2030-W01", "С духовая": "2030-W02", "Минимум": "2030-W03"}
PRESET_WEEKS = [("Базовая кухня", "2030-W01"), ("С духовкой", "2030-W02"), ("Минимум", "2030-W03")]


def scenario_presets(page, rec) -> None:
    page.goto(f"{BASE}/", wait_until="networkidle")
    page.locator('[data-mode-choice="admin"]').click()

    presets: list[dict] = []
    for name, week in PRESET_WEEKS:
        # 1. setup: только пресет, ничего больше не трогаем
        page.goto(f"{BASE}/setup", wait_until="networkidle")
        page.click(f'[data-preset]:has-text("{name}")')
        checked = page.locator('input[name="available_tool_ids"]:checked').count()
        total = page.locator('input[name="available_tool_ids"]').count()
        preset_values = page.locator(f'[data-preset]:has-text("{name}")').first.get_attribute("data-preset")
        page.click('button:has-text("Сохранить семью")')
        page.wait_for_load_state("networkidle")
        record(page, rec, f"setup после пресета «{name}»", {"preset_ids": preset_values,
                                                           "checked": checked, "total": total})
        presets.append({"preset": name, "preset_ids": preset_values, "checked": checked, "total": total})

        # 2. анкета → генерация
        open_week(page, week)
        record(page, rec, f"анкета периода {week} после пресета «{name}»")
        finish_survey(page, duration=7)
        record(page, rec, f"результат генерации {week} / {name}")
        h1 = page.locator("h1:visible").first.inner_text()
        status = page.locator("p.status").first.inner_text() if page.locator("p.status").count() else ""
        reasons = [li.inner_text() for li in page.locator("section.card ul li.warn").all()]
        accept = page.locator('form[action="/accept"] button').count()
        presets[-1].update({"week": week, "h1": h1, "status": status, "accept_buttons": accept,
                            "reasons": reasons[:5]})
        shot(page, rec, f"результат-{name}-{week}")

        # кандидаты: сколько реально доступно
        page.goto(f"{BASE}/candidates?week={week}", wait_until="networkidle")
        body = page.locator("main").inner_text()
        record(page, rec, f"кандидаты {week} / {name}")
        if "Кандидатов:" in body:
            line = next((ln for ln in body.splitlines() if ln.strip().startswith("Кандидатов:")), "")
            presets[-1]["candidates_line"] = line.strip()

    (bhelpers.OUT / "presets-result.json").write_text(
        __import__("json").dumps(presets, ensure_ascii=False, indent=2), encoding="utf-8")
    record(page, rec, "ИТОГ по пресетам", {"presets": presets})


if __name__ == "__main__":
    bhelpers.run(scenario_presets)
