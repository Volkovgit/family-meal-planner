"""Кейс 9/10: PDF покупок и новая ревизия недели с принятым меню."""
from __future__ import annotations

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parent))
import bhelpers  # noqa: E402
from bhelpers import BASE, OUT, finish_survey, open_week, record, shot  # noqa: E402

ACCEPTED = "2031-W07"


def scenario_pdf_and_revision(page, rec) -> None:
    page.goto(f"{BASE}/", wait_until="networkidle")
    page.locator('[data-mode-choice="admin"]').click()

    # --- PDF покупок
    page.goto(f"{BASE}/shopping?week={ACCEPTED}", wait_until="networkidle")
    heading = page.locator(".progress-heading h2").count()
    total = page.locator(".progress-heading h2").first.inner_text() if heading else "<нет>"
    positions = page.locator("article.shopping-item").count()
    with page.expect_download() as info:
        page.click('a:has-text("Скачать список PDF")')
    shop_pdf = OUT / "case09-shopping.pdf"
    info.value.save_as(str(shop_pdf))
    record(page, rec, "PDF покупок скачан")
    rec.events.append({"label": "КЕЙС 9 PDF покупок", "файл": str(shop_pdf),
                       "байт": shop_pdf.stat().st_size, "имя": info.value.suggested_filename,
                       "итого_на_странице": total, "позиций": positions})

    # --- КЕЙС 10: пересчёт недели с принятым меню
    page.goto(f"{BASE}/plan?week={ACCEPTED}", wait_until="networkidle")
    before = {"h1": page.locator("h1:visible").first.inner_text(),
              "ревизия": page.locator("p.small.admin-only").first.inner_text()}
    rec.events.append({"label": "КЕЙС 10 до пересчёта", **before})

    open_week(page, ACCEPTED)
    finish_survey(page, duration=7, start="2031-02-10")
    draft_url = page.url
    record(page, rec, "КЕЙС 10 новый черновик")
    shot(page, rec, "КЕЙС10-новый-черновик")
    rec.events.append({"label": "КЕЙС 10 черновик", "url": draft_url,
                       "статус": page.locator("p.status").first.inner_text()})

    page.goto(f"{BASE}/plan?week={ACCEPTED}", wait_until="networkidle")
    record(page, rec, "КЕЙС 10 меню без принятия нового")
    rec.events.append({"label": "КЕЙС 10 активное меню не изменилось",
                       "h1": page.locator("h1:visible").first.inner_text(),
                       "ревизия": page.locator("p.small.admin-only").first.inner_text(),
                       "url": page.url})
    shot(page, rec, "КЕЙС10-старое-активно")

    page.goto(draft_url, wait_until="networkidle")
    accept = page.locator('form[action="/accept"] button')
    rec.events.append({"label": "КЕЙС 10 кнопка принятия", "count": accept.count()})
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
                        "ревизия": (page.locator("p.small.admin-only").first.inner_text()
                                    if page.locator("p.small.admin-only").count() else "")})
        page.goto(f"{BASE}/plan?week={ACCEPTED}", wait_until="networkidle")
    rec.events.append({"label": "КЕЙС 10 обе ревизии по id", "результаты": results})
    shot(page, rec, "КЕЙС10-ревизии")


if __name__ == "__main__":
    bhelpers.run(scenario_pdf_and_revision)