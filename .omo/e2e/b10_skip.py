"""E2E-10: выбор желательных продуктов на шаге 2 сохраняется после «Пропустить»."""
from __future__ import annotations

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parent))
from alib import BASE, Recorder, open_week, run, setup_family  # noqa: E402


def checked_ids(page) -> list[str]:
    return page.evaluate(
        "() => Array.from(document.querySelectorAll('input[name=desired_ingredient_ids]:checked'))"
        ".map(i => i.value)")


def scenario_10_skip(page, rec: Recorder) -> None:
    setup_family(page, [("Маша", "1800")], no_repeat="3")
    week = "2030-W32"
    open_week(page, week)
    page.click('button[name="action"][value="next"]')
    page.wait_for_load_state("networkidle")
    page.goto(f"{BASE}/survey?week={week}&step=2", wait_until="networkidle")
    page.locator("details").filter(
        has=page.locator("summary:has-text('Выбрать отдельные продукты')")).first.locator(
        "summary").first.click()
    page.wait_for_timeout(100)
    boxes = page.locator('input[name="desired_ingredient_ids"]')
    rec.check("step2-picker", boxes.count() > 0, f"продуктов в списке: {boxes.count()}")
    picked = []
    for index in (0, 3, 7):
        box = boxes.nth(index)
        box.check()
        picked.append(box.get_attribute("value"))
    page.click('button[name="action"][value="next"]')
    page.wait_for_load_state("networkidle")
    page.goto(f"{BASE}/survey?week={week}&step=2", wait_until="networkidle")
    first = checked_ids(page)
    # Возвращаемся на шаг 2 и жмём «Пропустить».
    page.goto(f"{BASE}/survey?week={week}&step=2", wait_until="networkidle")
    second = checked_ids(page)
    page.click('button[name="action"][value="skip"]')
    page.wait_for_load_state("networkidle")
    after_skip = page.locator("main").inner_text()
    step3_desired = next((ln.strip() for ln in after_skip.splitlines()
                          if ln.strip().startswith("Желательные продукты")), "")
    page.goto(f"{BASE}/survey?week={week}&step=2", wait_until="networkidle")
    third = checked_ids(page)
    rec.step("шаг 2 после пропуска", page, body_limit=600)
    rec.check("skip-keeps", sorted(picked) == sorted(first) == sorted(second) == sorted(third),
              f"выбрано до: {picked}; после сохранения: {first}; повторно шаг 2: {second}; "
              f"после «Пропустить»: {third}; строка шага 3: «{step3_desired}»")


if __name__ == "__main__":
    run(scenario_10_skip)
