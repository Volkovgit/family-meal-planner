"""Точечная проверка сохранения анкеты семьи с пресетом «Минимум»."""
from __future__ import annotations

import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parent))
from ahelpers import BASE, Recorder, run  # noqa: E402


def scenario_setup_minimum(page, rec: Recorder) -> None:
    page.goto(f"{BASE}/setup", wait_until="networkidle")
    page.check('[name="restrictions_answer"][value="none"]')
    page.locator('[data-preset]:has-text("Минимум")').first.click()
    page.wait_for_timeout(200)
    checked = page.locator('input[type="checkbox"][name="available_tool_ids"]:checked').count()
    answer = page.locator('[name="tools_answer"]:checked')
    answer_value = answer.first.get_attribute("value") if answer.count() else None
    payload = page.evaluate(
        "() => Array.from(document.querySelectorAll('[name=available_tool_ids]'))"
        ".filter(i => i.checked).map(i => i.value)",
    )
    rec.events.append({"label": "до отправки", "note": json.dumps(
        {"checked": checked, "tools_answer": answer_value, "ids": payload}, ensure_ascii=False)})
    page.click('form[action="/setup"] button')
    page.wait_for_load_state("networkidle")
    rec.step("после отправки setup", page, body_limit=2500)
    body = page.locator("main").inner_text()
    rec.shot(page, "setup-минимум-ответ")
    rec.check("setup-minimum-saved", "сохран" in body.lower() or "Настройки семьи" in body,
              f"checked={checked}; answer={answer_value}; H1={page.locator('h1').first.inner_text().strip()}")
    page.goto(f"{BASE}/", wait_until="networkidle")
    rec.step("главная после сохранения", page, body_limit=800)


if __name__ == "__main__":
    run(scenario_setup_minimum)
