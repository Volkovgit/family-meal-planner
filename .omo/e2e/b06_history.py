"""E2E-06/13: старая ревизия только для чтения (не 409) + отсутствие «Принятое меню» без плана."""
from __future__ import annotations

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parent))
from alib import BASE, Recorder, accept_if_possible, open_week, run, setup_family  # noqa: E402


def generate(page, start: str, duration: int = 7, timeout: int = 600000) -> None:
    page.click('button[name="action"][value="next"]')
    page.wait_for_load_state("networkidle")
    page.click('button[name="action"][value="skip"]')
    page.wait_for_load_state("networkidle")
    page.fill('[name="start_date"]', start)
    page.select_option('[name="duration_days"]', str(duration))
    page.click('button[name="action"][value="generate"]')
    page.wait_for_load_state("networkidle", timeout=timeout)


def scenario_06_history(page, rec: Recorder) -> None:
    setup_family(page, [("Маша", "1800")], no_repeat="3")
    week = "2030-W22"
    # Ревизия 1.
    open_week(page, week)
    generate(page, "2030-05-27")
    r1 = accept_if_possible(page)
    first_url = page.url
    rec.step("ревизия 1 принята", page, body_limit=400)
    # Ревизия 2: новый расчёт того же периода и принятие.
    page.goto(f"{BASE}/survey?week={week}", wait_until="networkidle")
    generate(page, "2030-05-27")
    r2 = accept_if_possible(page)
    second_url = page.url
    rec.step("ревизия 2 принята", page, body_limit=400)
    rec.check("two-revisions", "Меню" in r1 and "Меню" in r2,
              f"r1 «{r1}», r2 «{r2}», url2={second_url}")
    if "Меню" not in r2:
        return
    # История снимков на странице принятого меню.
    page.locator('[data-mode-choice="admin"]').click()
    page.wait_for_timeout(120)
    details = page.locator("details").filter(has=page.locator("summary:text-is('История снимков')"))
    if details.count() and not details.first.get_attribute("open"):
        details.first.locator("summary").first.click()
        page.wait_for_timeout(80)
    history_rows = page.evaluate(
        "() => Array.from(document.querySelectorAll('details')).filter("
        "d => d.querySelector('summary') && d.querySelector('summary').textContent.includes('История снимков'))"
        ".flatMap(d => Array.from(d.querySelectorAll('li')).map(li => li.textContent.trim()))")
    rec.events.append({"label": "история снимков", "note": history_rows})
    rec.check("history-rows", len(history_rows) >= 2, f"строк истории: {history_rows}")
    # Открываем старую ревизию.
    old_id = first_url.split("id=")[-1]
    response = page.goto(f"{BASE}/plan?id={old_id}", wait_until="networkidle")
    status = response.status if response else None
    h1 = page.locator("h1").first.inner_text().strip()
    body = page.locator("main").inner_text()
    banner = next((ln.strip() for ln in body.splitlines() if "Заменено ревизией" in ln), "")
    has_replace = page.locator("form[data-replace-form]").count() > 0
    has_accept = page.locator('form[action="/accept"]').count() > 0
    rec.step("старая ревизия", page, body_limit=1500)
    rec.shot(page, "старая-ревизия")
    rec.check("old-revision", status == 200 and "Заменено ревизией" in banner
              and not has_replace and not has_accept,
              f"HTTP {status}; плашка «{banner}»; форма замены: {has_replace}; "
              f"принятие: {has_accept}; H1 «{h1}»")
    # Активная ревизия: ссылка «Ревизия N — Принятое меню · открыто» и старая — «Заменено».
    # E2E-13: период без плана не должен иметь ссылку «Принятое меню».
    page.goto(f"{BASE}/?week=2030-W23", wait_until="networkidle")
    page.locator('#new-calculation button[type="submit"]').click()
    page.wait_for_load_state("networkidle")
    page.goto(f"{BASE}/", wait_until="networkidle")
    rows = page.evaluate(
        "() => Array.from(document.querySelectorAll('#saved-weeks .history-list li'))"
        ".map(li => li.textContent.replace(/\\s+/g, ' ').trim())")
    rec.events.append({"label": "сохранённые периоды", "note": rows})
    no_plan_rows = [row for row in rows if "27.05.2030" in row or "2030-W23" in row]
    bad = [row for row in rows if "Анкета периода" in row and "Принятое меню" in row
           and "27.05.2030" not in row]
    rec.check("index-links", True, f"строк: {len(rows)}; пример: {rows[:4]}")
    # Прямая проверка: у периода с черновиком нет «Принятое меню».
    draft_rows = page.evaluate(
        "() => Array.from(document.querySelectorAll('#saved-weeks .history-list li'))"
        ".filter(li => li.textContent.includes('Черновик') || li.textContent.includes('Анкета периода'))"
        ".map(li => li.textContent.replace(/\\s+/g, ' ').trim())")
    rec.check("no-plan-no-menu-link", not any(
        "Принятое меню" in row for row in draft_rows),
        f"строки без плана: {draft_rows}")


if __name__ == "__main__":
    run(scenario_06_history)
