"""Сценарий 6: чистый прогон — замена блюда, ревизии, галочки покупок, PDF-текст, 31 день, история."""
from __future__ import annotations

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parent))
from harness import BASE, OUT, Recorder, run

WEEK = "2028-W02"


def note(page, rec: Recorder, label: str) -> None:
    visible_h1 = page.locator("h1:visible")
    rec.events.append({
        "label": label,
        "status": rec.navigations[-1]["status"] if rec.navigations else None,
        "h1": visible_h1.first.inner_text() if visible_h1.count() else None,
        "main": page.locator("main").inner_text()[:1200],
    })


def scenario_replace_and_revision(page, rec: Recorder) -> None:
    page.goto(f"{BASE}/", wait_until="networkidle")
    page.locator('[data-mode-choice="admin"]').click()

    # новый период
    page.goto(f"{BASE}/?week={WEEK}", wait_until="networkidle")
    page.locator('#new-calculation button[type="submit"]').click()
    page.wait_for_load_state("networkidle")
    page.click('button[name="action"][value="next"]')
    page.wait_for_load_state("networkidle")
    page.click('button[name="action"][value="skip"]')
    page.wait_for_load_state("networkidle")
    page.click('button[name="action"][value="generate"]')
    page.wait_for_load_state("networkidle", timeout=120000)
    note(page, rec, "генерация 2028-W02")
    page.screenshot(path=str(OUT / "shots" / "s06-generation.png"), full_page=True)

    if not page.locator('form[action="/accept"] button').count():
        return
    page.click('form[action="/accept"] button')
    page.wait_for_load_state("networkidle")
    note(page, rec, "первое принятие")
    plan_url = page.url
    plan_id = plan_url.split("id=")[1].split("&")[0]
    rec.events.append({"label": "plan_id", "id": plan_id})

    # --- замена блюда
    page.evaluate("""() => {
        for (const d of document.querySelectorAll('details')) {
            const s = d.querySelector(':scope > summary');
            if (s && s.textContent.includes('Заменить блюдо')) d.open = true;
        }
    }""")
    replace = page.locator('form[action="/replace"]')
    options = replace.locator('select[name="recipe_id"] option')
    texts = [options.nth(i).inner_text() for i in range(options.count())]
    rec.events.append({"label": "опции замены (первые 5)", "texts": texts[:5], "total": len(texts)})
    # выбрать рецепт, который подходит для завтрака, но не тот же
    index = next((i for i, t in enumerate(texts) if t.rstrip().endswith("/ zavtrak")), 0)
    replace.locator('select[name="day"]').select_option("1")
    replace.locator('select[name="meal"]').select_option("zavtrak")
    replace.locator('select[name="recipe_id"]').select_option(index=index)
    replace.locator('button:has-text("Проверить замену")').click()
    page.wait_for_load_state("networkidle")
    note(page, rec, "предпросмотр замены")
    page.screenshot(path=str(OUT / "shots" / "s06-замена-предпросмотр.png"), full_page=True)

    # порция вне правил
    servings_inputs = page.locator('form[action="/replace"] input[name^="servings_"]')
    if servings_inputs.count():
        values = [servings_inputs.nth(i).input_value() for i in range(servings_inputs.count())]
        rec.events.append({"label": "порции после замены", "values": values})

    # принять замену как новую ревизию
    accept = page.locator('form[action="/accept"] button')
    rec.events.append({"label": "кнопка принятия в предпросмотре", "count": accept.count()})
    if accept.count():
        accept.first.click()
        page.wait_for_load_state("networkidle")
        note(page, rec, "принятие ревизии 2")
        rec.events.append({"label": "ревизия", "text": page.locator("body").inner_text()[:300]})
        page.screenshot(path=str(OUT / "shots" / "s06-ревизия2.png"), full_page=True)

    # --- галочки покупок: отметить, перезагрузить, проверить
    page.goto(f"{BASE}/shopping?week={WEEK}", wait_until="networkidle")
    first = page.locator("form.shopping-check").first
    name = first.locator("..").inner_text()[:60]
    first.locator('input[name="bought"]').check()
    first.locator("button").click()
    page.wait_for_load_state("networkidle")
    checked_after = page.locator('input[name="bought"]:checked').count()
    page.reload(wait_until="networkidle")
    checked_reloaded = page.locator('input[name="bought"]:checked').count()
    rec.events.append({"label": "галочка покупки", "name": name, "after": checked_after,
                       "after_reload": checked_reloaded})
    # снять
    checked_form = page.locator('form.shopping-check:has(input[name="bought"]:checked)').first
    if checked_form.count():
        checked_form.locator('input[name="bought"]').uncheck()
        checked_form.locator("button").click()
        page.wait_for_load_state("networkidle")
        rec.events.append({"label": "галочка снята",
                           "checked": page.locator('input[name="bought"]:checked').count()})

    # --- PDF и текст
    with page.expect_download() as info:
        page.click('a:has-text("Скачать список PDF")')
    download = info.value
    target = OUT / "s06-shopping.pdf"
    download.save_as(str(target))
    rec.events.append({"label": "PDF", "name": download.suggested_filename, "bytes": target.stat().st_size})

    # --- история: ссылка «Принятое меню» для периода без плана
    page.goto(f"{BASE}/", wait_until="networkidle")
    history = page.locator("#saved-weeks")
    rec.events.append({"label": "история", "text": history.inner_text()[:1500]})
    rec.screenshot(page, "история")
    # перейти по первой ссылке «Принятое меню»
    links = page.locator('#saved-weeks a:has-text("Принятое меню")')
    rec.events.append({"label": "ссылок «Принятое меню»", "count": links.count()})
    if links.count():
        href = links.first.get_attribute("href")
        page.goto(f"{BASE}{href}", wait_until="networkidle")
        note(page, rec, f"переход по «Принятое меню» {href}")
        page.screenshot(page, "история-переход")

    # --- 31 день
    page.goto(f"{BASE}/?week=2028-04-03-P31", wait_until="networkidle")
    page.locator('#new-calculation button[type="submit"]').click()
    page.wait_for_load_state("networkidle")
    page.click('button[name="action"][value="next"]')
    page.wait_for_load_state("networkidle")
    page.click('button[name="action"][value="skip"]')
    page.wait_for_load_state("networkidle")
    page.select_option('[name="duration_days"]', "31")
    page.click('button[name="action"][value="generate"]')
    page.wait_for_load_state("networkidle", timeout=180000)
    note(page, rec, "генерация 31 день")
    page.screenshot(page, "31-день")


if __name__ == "__main__":
    run(scenario_replace_and_revision)
