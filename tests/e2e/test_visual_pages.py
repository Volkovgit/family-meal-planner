"""Визуальный контроль основных страниц: скриншот и базовая структура."""
from __future__ import annotations

import re
from datetime import datetime
from zoneinfo import ZoneInfo

import pytest

pytestmark = pytest.mark.e2e
playwright = pytest.importorskip("playwright.sync_api")
expect = playwright.expect


def test_start_page_visual(page, steps, e2e_base_url: str) -> None:
    response = page.goto(f"{e2e_base_url}/start")
    assert response is not None and response.status == 200
    expect(page.locator("h1")).to_have_text("Составим меню для семьи")
    expect(page.locator('form[method="post"][action="/start"]')).to_be_visible()
    member_rows = page.locator("#members .member-row")
    expect(member_rows).to_have_count(2)
    # P0-01: участники предзаполнены из профиля семьи.
    expect(member_rows.nth(0).locator('input[name="member_label"]')).to_have_value("Аня")
    expect(member_rows.nth(0).locator('input[name="member_kcal"]')).to_have_value("1800")
    expect(member_rows.nth(1).locator('input[name="member_label"]')).to_have_value("Борис")
    expect(member_rows.nth(1).locator('input[name="member_kcal"]')).to_have_value("2400")
    # Простой режим: только «Кто ест» и «На сколько дней», без перекусов.
    expect(page.locator('nav.slot-switch a[href="/start?mode=simple"]')).to_have_attribute(
        "aria-current", "page"
    )
    expect(page.locator('nav.slot-switch a[href="/start?mode=advanced"]')).not_to_have_attribute(
        "aria-current", "page"
    )
    expect(page.locator("#members")).to_be_visible()
    expect(page.locator('input[name="duration_days"]')).to_have_count(2)
    expect(page.locator('select[name="snacks_per_day"]')).to_have_count(0)
    expect(page.locator('input[name="add_snacks"]')).to_have_count(0)
    expect(page.locator("#meal-settings")).to_have_count(0)
    steps.shot("start")
    # Новая строка участника получает уникальные id и подпись кнопки удаления.
    page.locator("#add-member").click()
    member_rows = page.locator("#members .member-row")
    expect(member_rows).to_have_count(3)
    duplicates = member_rows.locator("[id]").evaluate_all(
        "els => { const ids = els.map(e => e.id); return ids.filter((id, i) => ids.indexOf(id) !== i); }"
    )
    assert duplicates == []
    member_rows.nth(2).locator('input[name="member_label"]').fill("Миша")
    expect(member_rows.nth(2).locator("[data-remove-member]")).to_have_attribute(
        "aria-label", "Удалить участника Миша"
    )


def test_start_advanced_page_visual(page, steps, e2e_base_url: str) -> None:
    response = page.goto(f"{e2e_base_url}/start?mode=advanced")
    assert response is not None and response.status == 200
    expect(page.locator("h1")).to_have_text("Составим меню для семьи")
    expect(page.locator('form[method="post"][action="/start"]')).to_be_visible()
    expect(page.locator('nav.slot-switch a[href="/start?mode=advanced"]')).to_have_attribute(
        "aria-current", "page"
    )
    expect(page.locator('nav.slot-switch a[href="/start?mode=simple"]')).not_to_have_attribute(
        "aria-current", "page"
    )
    expect(page.locator("#presets-title")).to_have_text("Пресеты меню")
    expect(page.locator("#excluded")).to_be_visible()
    expect(page.locator("#allergen")).to_be_visible()
    expect(page.locator("#meal-settings")).to_be_visible()
    expect(page.locator('input[name="add_snacks"]')).to_be_visible()
    expect(page.locator('select[name="snacks_per_day"] option')).to_have_count(4)
    expect(page.locator("#budget")).to_be_visible()
    expect(page.locator("#preferences")).to_be_visible()
    expect(page.locator("#cook-two-days")).to_be_visible()
    expect(page.locator('input[name="duration_days"]')).to_have_count(2)
    steps.shot("start-advanced")


def test_setup_page_visual(page, steps, e2e_base_url: str) -> None:
    response = page.goto(f"{e2e_base_url}/setup")
    assert response is not None and response.status == 200
    expect(page.locator("h1")).to_have_text("Настройки семьи")
    expect(page.locator('form[action="/setup"]')).to_be_visible()
    expect(page.locator("#members .member-row")).to_have_count(2)
    expect(page.locator("#kitchen-tools")).to_be_visible()
    steps.shot("setup")


def test_survey_page_visual(page, steps, e2e_base_url: str) -> None:
    iso = datetime.now(ZoneInfo("Europe/Moscow")).date().isocalendar()
    week = f"{iso.year}-W{iso.week:02d}"
    response = page.goto(f"{e2e_base_url}/survey?week={week}")
    assert response is not None and response.status == 200
    expect(page.locator("h1")).to_have_text("Какие продукты исключить?")
    expect(page.locator('form[action^="/survey/"]')).to_be_visible()
    expect(page.locator(".step-list li")).to_have_count(3)
    steps.shot("survey")


def test_catalog_page_visual(page, steps, e2e_base_url: str) -> None:
    # P1-03: /catalog — обычная страница без админ-режима и без cookie.
    response = page.goto(f"{e2e_base_url}/catalog")
    assert response is not None and response.status == 200
    expect(page.locator("h1")).to_have_text("Каталог рецептов и продуктов")
    expect(page.locator("section.admin-only")).to_have_count(0)
    expect(page.locator('form[action="/catalog/seed-tools"]')).to_have_count(1)
    # Приёмочный каталог заполнен: пустых состояний быть не должно.
    expect(page.locator("[data-empty]")).to_have_count(0)
    steps.shot("catalog")


def test_feedback_any_visual(page, steps, e2e_base_url: str) -> None:
    response = page.goto(f"{e2e_base_url}/feedback?meal=any")
    assert response is not None and response.status == 200
    expect(page.locator("h1")).to_have_text("Оценки блюд")
    expect(page.locator(".slot-switch .chip")).to_have_count(5)
    expect(page.locator('form[action="/feedback/vote"]')).to_have_count(2)
    expect(page.locator('input[name="meal_slot"]').first).to_have_value("any")
    expect(page.locator(".feedback-card")).to_be_visible()
    expect(page.locator(".feedback-card h2")).to_be_visible()
    expect(page.locator(".feedback-card h2")).not_to_have_text("")
    expect(page.get_by_role("link", name=re.compile("^Все$"))).to_have_attribute(
        "aria-current", "page"
    )
    expect(page.locator(".slot-switch a[aria-current]")).to_have_count(1)
    steps.shot("feedback-any")
