"""Сценарий 4: админ-разделы, ошибки ввода, мобильный вид."""
from __future__ import annotations

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parent))
from harness import BASE, OUT, Recorder, run
from playwright.sync_api import TimeoutError as PWTimeout

WEEK = "2027-W03"


def note_errors(page, rec: Recorder, label: str) -> None:
    visible_h1 = page.locator("h1:visible")
    rec.events.append({
        "label": label,
        "status": rec.navigations[-1]["status"] if rec.navigations else None,
        "visible_h1": visible_h1.first.inner_text() if visible_h1.count() else None,
        "main": page.locator("main").inner_text()[:900],
        "title": page.title(),
    })


def open_details(page, text: str) -> None:
    page.evaluate(
        """(needle) => {
            for (const d of document.querySelectorAll('details')) {
                const s = d.querySelector(':scope > summary');
                if (s && s.textContent.includes(needle)) { d.open = true; }
            }
        }""", text)


def block(page, text: str):
    """details-блок с прямым summary, содержащим текст."""
    return page.locator("details").filter(
        has=page.locator(":scope > summary", has_text=text)).first


def scenario_admin_and_errors(page, rec: Recorder) -> None:
    page.goto(f"{BASE}/", wait_until="networkidle")
    page.locator('[data-mode-choice="admin"]').click()

    # --- Каталог
    page.goto(f"{BASE}/catalog", wait_until="networkidle")
    rec.step("каталог", page)
    rec.screenshot(page, "каталог")
    rec.events.append({"label": "каталог: счётчики", **page.evaluate(
        "() => ({details: document.querySelectorAll('details').length,"
        " textareas: document.querySelectorAll('textarea').length,"
        " forms: document.querySelectorAll('form').length})")})

    # пустое имя ингредиента
    open_details(page, "Добавить: Ингредиенты")
    form = page.locator('form:has(textarea[name="document"]):visible').first
    form.locator('button[value="save"]').click()
    page.wait_for_load_state("networkidle")
    note_errors(page, rec, "добавить ингредиент с пустым именем")
    rec.screenshot(page, "каталог-пустое-имя")

    # невалидный JSON
    page.goto(f"{BASE}/catalog", wait_until="networkidle")
    open_details(page, "Добавить: Ингредиенты")
    form = page.locator('form:has(textarea[name="document"]):visible').first
    form.locator('textarea[name="document"]').fill("не json {{{")
    form.locator('button[value="save"]').click()
    page.wait_for_load_state("networkidle")
    note_errors(page, rec, "невалидный JSON ингредиента")
    rec.screenshot(page, "каталог-битый-json")

    # рецепт: пустое название, 0 ккал
    page.goto(f"{BASE}/catalog", wait_until="networkidle")
    open_details(page, "Добавить: Карточки рецептов")
    simple = page.locator('form:has(input[name="editor"]):visible').first
    simple.locator('[name="title_ru"]').fill("")
    simple.locator('[name="kcal"]').fill("0")
    simple.locator('[name="base_servings"]').fill("2")
    simple.locator('button[value="save"]').click()
    page.wait_for_load_state("networkidle")
    note_errors(page, rec, "рецепт с пустым названием и 0 ккал")
    rec.screenshot(page, "каталог-пустой-рецепт")

    # --- Магазины
    page.goto(f"{BASE}/stores", wait_until="networkidle")
    rec.step("магазины", page)
    try:
        page.click('button:has-text("Найти через MCP")', timeout=5000)
        page.wait_for_load_state("networkidle", timeout=90000)
        note_errors(page, rec, "поиск магазина через MCP без сети")
    except PWTimeout as exc:
        rec.events.append({"label": "поиск магазина: таймаут", "error": str(exc)[:300]})
    rec.screenshot(page, "магазины")

    # ручная точка с неполным JSON
    page.goto(f"{BASE}/stores", wait_until="networkidle")
    open_details(page, "Ручной ввод точки")
    manual = page.locator('form:has(textarea[name="document"]):visible').first
    manual.locator('textarea[name="document"]').fill('{"id": 0}')
    manual.locator('button:has-text("Добавить точку")').click()
    page.wait_for_load_state("networkidle")
    note_errors(page, rec, "ручная точка без полей")

    # --- Цены
    page.goto(f"{BASE}/prices", wait_until="networkidle")
    rec.step("цены без точки", page)
    rec.screenshot(page, "цены-без-точки")

    # --- Ошибки адресов
    for path in ("/plan?week=2099-W01", "/preview?id=99999", "/shopping?id=99999",
                 "/survey?week=2099-W01", "/survey?week=2027-W03&step=9",
                 "/pdf?id=99999", "/catalog/nope", "/plan?id=99999",
                 "/?week=плохой-ключ", "/plan?week=2027-W03&id=99999"):
        page.goto(f"{BASE}{path}", wait_until="networkidle")
        note_errors(page, rec, f"GET {path}")
        rec.screenshot(page, f"ошибка{path}".replace("/", "_").replace("?", "_").replace("=", "-"))

    # --- POST без CSRF
    status = page.evaluate(
        "async () => { const r = await fetch('/setup', {method:'POST',"
        " headers:{'Content-Type':'application/x-www-form-urlencoded'}, body:'version=0'});"
        " return r.status; }")
    rec.events.append({"label": "POST /setup без CSRF", "status": status})

    # --- Мобильный вид
    page.set_viewport_size({"width": 390, "height": 844})
    for path, name in ((f"/plan?week={WEEK}", "мобильное меню"),
                       ("/setup", "мобильные настройки"),
                       (f"/shopping?week={WEEK}", "мобильные покупки"),
                       ("/", "мобильная главная")):
        page.goto(f"{BASE}{path}", wait_until="networkidle")
        rec.screenshot(page, name)
        rec.events.append({"label": name, **page.evaluate(
            "() => ({docW: document.documentElement.scrollWidth, winW: window.innerWidth,"
            " overflow: document.documentElement.scrollWidth > window.innerWidth + 1})")})


if __name__ == "__main__":
    run(scenario_admin_and_errors)
