"""Кейсы 5, 7, 9, 10: галочки покупок, ссылка «Принятое меню» без плана, PDF, новая ревизия недели."""
from __future__ import annotations

import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parent))
import bhelpers  # noqa: E402
from bhelpers import BASE, OUT, finish_survey, open_week, record, shot  # noqa: E402

ACCEPTED = "2031-W07"


def scenario_shopping_history_pdf(page, rec) -> None:
    page.goto(f"{BASE}/", wait_until="networkidle")
    page.locator('[data-mode-choice="admin"]').click()

    # ---------- КЕЙС 5: галочки покупок
    page.goto(f"{BASE}/shopping?week={ACCEPTED}", wait_until="networkidle")
    record(page, rec, "список покупок (исходно)")
    shot(page, rec, "покупки-исходно")
    items = page.locator("article.shopping-item")
    rec.events.append({"label": "позиций в списке", "count": items.count()})
    first = page.locator("form.shopping-check").first
    label = first.get_attribute("action")
    name = items.first.locator(".shopping-name").inner_text()
    checkbox = first.locator('input[name="bought"]')
    before = checkbox.is_checked()
    checkbox.check()
    first.locator("button").click()
    page.wait_for_load_state("networkidle")
    url_after = page.url
    checked_after = page.locator('input[name="bought"]:checked').count()
    shot(page, rec, "покупки-после-галочки")
    page.reload(wait_until="networkidle")
    checked_reload = page.locator('input[name="bought"]:checked').count()
    names_checked = page.locator('form.shopping-check:has(input[name="bought"]:checked)').count()
    record(page, rec, "покупки после перезагрузки")
    rec.events.append({"label": "КЕЙС 5 галочка", "позиция": name, "было_отмечено": before,
                       "после_клика": checked_after, "после_перезагрузки": checked_reload,
                       "url": url_after, "форм_с_галочкой": names_checked})

    # снять галочку и проверить повторное сохранение
    checked_form = page.locator('form.shopping-check:has(input[name="bought"]:checked)').first
    if checked_form.count():
        checked_form.locator('input[name="bought"]').uncheck()
        checked_form.locator("button").click()
        page.wait_for_load_state("networkidle")
        page.reload(wait_until="networkidle")
        rec.events.append({"label": "КЕЙС 5 снятие галочки",
                           "после_перезагрузки": page.locator('input[name="bought"]:checked').count()})

    # двойное сохранение одной и той же формы в двух вкладках (проверка previous)
    page.goto(f"{BASE}/shopping?week={ACCEPTED}", wait_until="networkidle")
    tab2 = page.context.new_page()
    tab2.goto(f"{BASE}/shopping?week={ACCEPTED}", wait_until="networkidle")
    form1 = page.locator("form.shopping-check").nth(1)
    form2 = tab2.locator("form.shopping-check").nth(1)
    form1.locator('input[name="bought"]').check()
    form1.locator("button").click()
    page.wait_for_load_state("networkidle")
    form2.locator('input[name="bought"]').check()
    form2.locator("button").click()
    tab2.wait_for_load_state("networkidle")
    record(tab2, rec, "КЕЙС 5 устаревшая форма галочки")
    shot(tab2, rec, "покупки-конфликт-галочки")
    tab2.close()

    # ---------- КЕЙС 7: «Принятое меню» для недели без плана
    open_week(page, "2032-W05")
    record(page, rec, "создана анкета без генерации 2032-W05")
    page.goto(f"{BASE}/", wait_until="networkidle")
    history = page.locator("#saved-weeks li")
    texts = [history.nth(i).inner_text() for i in range(history.count())]
    rec.events.append({"label": "история недель", "строки": texts})
    first_link = page.locator('#saved-weeks a:has-text("Принятое меню")').first
    href = first_link.get_attribute("href")
    response = page.goto(f"{BASE}{href}", wait_until="networkidle")
    record(page, rec, f"КЕЙС 7 переход «Принятое меню» {href}",
           {"http_status": response.status if response else None})
    shot(page, rec, "история-принятое-без-плана")

    # конкретно для недели без плана
    link_2032 = page.locator('#saved-weeks a:has-text("Принятое меню")')
    rec.events.append({"label": "всего ссылок «Принятое меню»", "count": link_2032.count()})

    # ---------- КЕЙС 9: PDF меню и PDF покупок
    page.goto(f"{BASE}/plan?week={ACCEPTED}", wait_until="networkidle")
    with page.expect_download() as info:
        page.click('a:has-text("Скачать PDF")')
    menu_pdf = OUT / "case09-menu.pdf"
    info.value.save_as(str(menu_pdf))
    rec.events.append({"label": "PDF меню", "файл": str(menu_pdf), "байт": menu_pdf.stat().st_size,
                       "имя": info.value.suggested_filename})

    page.goto(f"{BASE}/shopping?week={ACCEPTED}", wait_until="networkidle")
    with page.expect_download() as info2:
        page.click('a:has-text("Скачать список PDF")')
    shop_pdf = OUT / "case09-shopping.pdf"
    info2.value.save_as(str(shop_pdf))
    rec.events.append({"label": "PDF покупок", "файл": str(shop_pdf), "байт": shop_pdf.stat().st_size,
                       "имя": info2.value.suggested_filename})
    total_text = page.locator(".progress-heading h2").first.inner_text()
    rec.events.append({"label": "итого на странице покупок", "текст": total_text})

    # ---------- КЕЙС 10: новый расчёт для недели с принятым меню
    page.goto(f"{BASE}/plan?week={ACCEPTED}", wait_until="networkidle")
    old_h1 = page.locator("h1:visible").first.inner_text()
    old_revision = page.locator("p.small.admin-only").first.inner_text()
    rec.events.append({"label": "КЕЙС 10 до нового расчёта", "h1": old_h1, "ревизия": old_revision})

    open_week(page, ACCEPTED)
    record(page, rec, "КЕЙС 10 анкета существующей недели")
    finish_survey(page, duration=7, start="2031-02-10")
    record(page, rec, "КЕЙС 10 новый расчёт")
    shot(page, rec, "КЕЙС10-новый-расчёт")
    new_status = page.locator("p.status").first.inner_text()
    new_draft_url = page.url
    rec.events.append({"label": "КЕЙС 10 новый расчёт: статус", "статус": new_status, "url": new_draft_url})

    # старое меню всё ещё активно?
    page.goto(f"{BASE}/plan?week={ACCEPTED}", wait_until="networkidle")
    record(page, rec, "КЕЙС 10 меню после нового черновика (без принятия)")
    shot(page, rec, "КЕЙС10-старое-меню-активно")
    active_h1 = page.locator("h1:visible").first.inner_text()
    rec.events.append({"label": "КЕЙС 10 активное меню после нового черновика", "h1": active_h1,
                       "url": page.url,
                       "ревизия": page.locator("p.small.admin-only").first.inner_text()})

    # история снимков: обе ревизии по id
    page.goto(new_draft_url, wait_until="networkidle")
    accept_form = page.locator('form[action="/accept"] button')
    rec.events.append({"label": "КЕЙС 10 кнопка принятия нового черновика", "count": accept_form.count()})
    if accept_form.count():
        accept_form.first.click()
        page.wait_for_load_state("networkidle")
        record(page, rec, "КЕЙС 10 новая ревизия принята")
        shot(page, rec, "КЕЙС10-новая-ревизия-принята")

    # обе ревизии по id читаются
    history_links = page.locator("details.card.admin-only ul li a")
    pairs = [(history_links.nth(i).inner_text(), history_links.nth(i).get_attribute("href"))
             for i in range(history_links.count())]
    rec.events.append({"label": "КЕЙС 10 история снимков", "ссылки": pairs})
    statuses = []
    for text, href in pairs:
        resp = page.goto(f"{BASE}{href}", wait_until="networkidle")
        statuses.append({"подпись": text, "href": href,
                         "http": resp.status if resp else None,
                         "h1": page.locator("h1:visible").first.inner_text(),
                         "ревизия": (page.locator("p.small.admin-only").first.inner_text()
                                     if page.locator("p.small.admin-only").count() else "")})
    rec.events.append({"label": "КЕЙС 10 обе ревизии по id", "результаты": statuses})
    shot(page, rec, "КЕЙС10-история-ревизий")

    (OUT / "case7-10-data.json").write_text(json.dumps({
        "rec": rec.events[-8:]}, ensure_ascii=False, indent=2), encoding="utf-8")


if __name__ == "__main__":
    bhelpers.run(scenario_shopping_history_pdf)
