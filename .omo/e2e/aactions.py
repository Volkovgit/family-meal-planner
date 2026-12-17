"""Общие действия приёмки: настройка семьи, анкета, генерация."""
from __future__ import annotations

from datetime import date, timedelta

from playwright.sync_api import Page

from ahelpers import BASE


def save_setup(page: Page) -> None:
    """Нажать именно «Сохранить семью», а не «Убрать»/«＋ Добавить участника»."""
    page.locator('form[action="/setup"] .actions button:has-text("Сохранить семью")').click()
    page.wait_for_load_state("networkidle")


def setup_family(page: Page, members: list[tuple[str, str]], *, preset: str | None = None,
                 extra_tools: list[str] | None = None, no_repeat: str = "3") -> int:
    page.goto(f"{BASE}/setup", wait_until="networkidle")
    while page.locator(".member-row").count() < len(members):
        page.click("#add-member")
    while page.locator(".member-row").count() > len(members):
        page.locator(".member-row").last.locator("[data-remove-member]").click()
    for index, (label, kcal) in enumerate(members):
        row = page.locator(".member-row").nth(index)
        row.locator('[name="member_label"]').fill(label)
        row.locator('[name="member_kcal"]').fill(kcal)
    page.check('[name="restrictions_answer"][value="none"]')
    if preset:
        page.locator(f'[data-preset]:has-text("{preset}")').first.click()
        page.wait_for_timeout(120)
    for tool_id in extra_tools or []:
        box = page.locator(f'input[type="checkbox"][name="available_tool_ids"][value="{tool_id}"]')
        if box.count() and not box.first.is_checked():
            box.first.check()
    page.wait_for_timeout(120)
    page.fill('[name="no_repeat_days"]', no_repeat)
    checked = page.locator('input[type="checkbox"][name="available_tool_ids"]:checked').count()
    save_setup(page)
    return checked


def start_week(page: Page, week: str) -> None:
    page.goto(f"{BASE}/?week={week}", wait_until="networkidle")
    page.locator('#new-calculation button[type="submit"]').click()
    page.wait_for_load_state("networkidle")


def survey_to_result(page: Page, *, start: date, duration: int = 7,
                     desired: list[int] | None = None, excluded: list[int] | None = None,
                     timeout: int = 240000) -> None:
    """Шаг 1 → шаг 2 → шаг 3 → «Рассчитать меню»."""
    page.click('button[name="action"][value="next"]')
    page.wait_for_load_state("networkidle")
    for ingredient_id in desired or []:
        box = page.locator(f'input[name="desired_ingredient_ids"][value="{ingredient_id}"]')
        if box.count():
            box.first.check()
    page.click('button[name="action"][value="next"]')
    page.wait_for_load_state("networkidle")
    page.fill('[name="start_date"]', start.isoformat())
    page.select_option('[name="duration_days"]', str(duration))
    page.click('button[name="action"][value="generate"]')
    page.wait_for_load_state("networkidle", timeout=timeout)
    page.wait_for_timeout(300)


def next_monday(offset_weeks: int = 0) -> date:
    today = date.today()
    monday = today + timedelta(days=(7 - today.weekday()) % 7 or 7)
    return monday + timedelta(weeks=offset_weeks)
