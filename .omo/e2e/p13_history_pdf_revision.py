"""Кейсы 7, 9, 10: ссылка «Принятое меню» без плана, PDF (текст), новая ревизия существующей недели."""
from __future__ import annotations

import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parent))
import bhelpers  # noqa: E402
from bhelpers import BASE, OUT, finish_survey, open_week, record, shot  # noqa: E402

ACCEPTED = "2031-W07"
EMPTY_WEEK = "2032-W05"


def scenario_history_pdf_revision(page, rec) -> None:
    page.goto(f"{BASE}/", wait_until="networkidle")
    page.locator('[data-mode-choice="admin"]').click()

    # ---------- КЕЙС 7: неделя без принятого меню
    open_week(page, EMPTY_WEEK)
    record(page, rec, f"создана анкета {EMPTY_WEEK} без расчёта")
    page.goto(f"{BASE}/", wait_until="networkidle")
    rows = page.locator("#saved-weeks > ul > li")
    rec.events.append({"label": "КЕЙС 7 история недель",
                       "строки": [rows.nth(i).inner_text() for i in range(rows.count())]})
    shot(page, rec, "КЕЙС7-история")

    links = page.locator('#saved-weeks > ul > li a:has-text("Принятое меню")')
    rec.events.append({"label": "КЕЙС 7 ссылок «Принятое меню»", "count": links.count()})
    for i in range(links.count()):
        href = links.nth(i).get_attribute("href")
        row_text = links.nth(i).locator("xpath=ancestor::li[1]").inner_text()
        resp = page.goto(f"{BASE}{href}", wait_until="networkidle")
        record(page, rec, f"КЕЙС 7 переход {href}",
               {"http_status": resp.status if resp else None, "строка_истории": row_text})
        shot(page, rec, f"КЕЙС7-переход-{i}")
        page.goto(f"{BASE}/", wait_until="networkidle")

    # ---------- КЕЙС 9: PDF меню и покупок
    page.goto(f"{BASE}/plan?week={ACCEPTED}", wait_until="networkidle")
    with page.expect_download() as info:
        page.click('a:has-text("Скачать PDF")')
    menu_pdf = OUT / "case09-menu.pdf"
    info.value.save_as(str(menu_pdf))
    rec.events.append({"label": "PDF меню", "файл": str(menu_pdf), "байт": menu_pdf.stat().st_size,
                       "имя": info.value.suggested_filename})

    page.goto(f"{BASE}/shopping?week={ACCEPTED}", wait_until="networkidle")
    total = page.locator(".progress-heading h2").first.inner_text()
    positions = page.locator("article.shopping-item").count()
    with page.expect_download() as info2:
        page.click('a:has-text("Скачать список PDF")')
    shop_pdf = OUT / "case09-shopping.pdf"
    info2.value.save_as(str(shop_pdf))
    rec.events.append({"label": "PDF покупок", "файл": str(shop_pdf), "байт": shop_pdf.stat().st_size,
                       "имя": info2.value.suggested_filename, "итого": total, "позиций": positions})

    # ---------- КЕЙС 10: новый расчёт недели с принятым меню
    page.goto(f"{BASE}/plan?week={ACCEPTED}", wait_until="networkidle")
    before = {"h1": page.locator("h1:visible").first.inner_text(),
              "ревизия": page.locator("p.small.admin-only").first.inner_text(),
              "url": page.url}
    rec.events.append({"label": "КЕЙС 10 до пересчёта", **before})

    open_week(page, ACCEPTED)
    record(page, rec, "КЕЙС 10 анкета существующей недели")
    finish_survey(page, duration=7, start="2031-02-10")
    record(page, rec, "КЕЙС 10 новый черновик")
    shot(page, rec, "КЕЙС10-новый-черновик")
    draft_url = page.url
    rec.events.append({"label": "КЕЙС 10 новый черновик: url/статус", "url": draft_url,
                       "статус": page.locator("p.status").first.inner_text()})

    page.goto(f"{BASE}/plan?week={ACCEPTED}", wait_until="networkidle")
    record(page, rec, "КЕЙС 10 активное меню после нового черновика")
    shot(page, rec, "КЕЙС10-старое-осталось")
    rec.events.append({"label": "КЕЙС 10 активное меню не изменилось",
                       "h1": page.locator("h1:visible").first.inner_text(),
                       "ревизия": page.locator("p.small.admin-only").first.inner_text(),
                       "url": page.url})

    page.goto(draft_url, wait_until="networkidle")
    accept = page.locator('form[action="/accept"] button')
    rec.events.append({"label": "КЕЙС 10 кнопка принятия черновика", "count": accept.count()})
    if accept.count():
        accept.first.click()
        page.wait_for_load_state("networkidle")
        record(page, rec, "КЕЙС 10 новая ревизия принята")
        shot(page, rec, "КЕЙС10-новая-ревизия")

    hist = page.locator("details.card.admin-only ul li a")
    pairs = [(hist.nth(i).inner_text(), hist.nth(i).get_attribute("href")) for i in range(hist.count())]
    rec.events.append({"label": "КЕЙС 10 история снимков", "ссылки": pairs})
    results = []
    for text, href in pairs:
        resp = page.goto(f"{BASE}{href}", wait_until="networkidle")
        results.append({"подпись": text, "href": href, "http": resp.status if resp else None,
                        "h1": page.locator("h1:visible").first.inner_text(),
                        "ревизия": page.locator("p.small.admin-only").first.inner_text()
                        if page.locator("p.small.admin-only").count() else ""})
    rec.events.append({"label": "КЕЙС 10 обе ревизии по id", "результаты": results})
    shot(page, rec, "КЕЙС10-история-ревизий")

    (OUT / "case7-9-10.json").write_text(json.dumps(
        {k: v for k, v in rec.events[-12:] if True}, ensure_ascii=False, indent=2), encoding="utf-8")


if __name__ == "__main__":
    bhelpers.run(scenario_history_pdf_revision)
