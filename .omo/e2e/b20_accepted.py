"""E2E-20/21/22 на уже принятых меню (план 49: 2 участника; 63: 31 день)."""
from __future__ import annotations

import re
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parent))
from alib import BASE, Recorder, run  # noqa: E402


def open_all(page, summary_text: str) -> None:
    locator = page.locator("details").filter(has=page.locator(f"summary:text-is('{summary_text}')"))
    count = locator.count()
    for index in range(count):
        item = locator.nth(index)
        if not item.get_attribute("open"):
            item.locator("summary").first.click()
            page.wait_for_timeout(30)


def scenario_20_accepted(page, rec: Recorder) -> None:
    page.goto(f"{BASE}/plan?id=49", wait_until="networkidle")
    h1 = page.locator("h1").first.inner_text().strip()
    body = page.locator("main").inner_text()
    rec.check("plan-8-h1", "Меню на 7 дней" in page.locator("title").inner_text()
              and "7 дней" in body,
              f"H1 «{h1}»; title «{page.locator('title').inner_text()}»; "
              f"«7 дней» в тексте: {'7 дней' in body}")
    rec.check("plan-accepted-status", "Меню принято" in body,
              f"статус: «{body.splitlines()[body.splitlines().index('Меню принято · все 7 дней')] if 'Меню принято · все 7 дней' in body else 'нет'}»")
    open_all(page, "Порции для семьи")
    text = "\n".join(page.locator(".day-card").all_inner_texts())
    one = "1\xa0порция" in text
    many = "порции" in text
    bad = re.findall(r"\b(?:1|21|31|41|51)\xa0?порции\b", text) + \
        re.findall(r"\b(?:2|3|4|22|23|24)\xa0?порция\b", text)
    rec.check("portions-word", one and many and not bad,
              f"«1 порция»: {one}; примеры форм: "
              f"{sorted(set(re.findall(r'[0-9,]+\\xa0?порци[а-я]+', text)))[:10]}; странные: {bad[:5]}")
    # PDF меню: заголовок и подписи.
    response = page.request.get(f"{BASE}/pdf?id=49")
    target = Path(".omo/e2e/pdf-accept/menu-49.pdf")
    target.write_bytes(response.body())
    import fitz
    with fitz.open(str(target)) as document:
        pdf_text = "\n".join(p.get_text() for p in document)
    rec.check("pdf-7-days", "7 дней" in pdf_text or "7 день" in pdf_text,
              f"фрагмент: {[ln for ln in pdf_text.splitlines() if 'дн' in ln][:4]}")
    rec.events.append({"label": "PDF меню (фрагмент)", "body": pdf_text[:1200]})
    # 31 день: план 63.
    page.goto(f"{BASE}/plan?id=63", wait_until="networkidle")
    h1 = page.locator("h1").first.inner_text().strip()
    body = page.locator("main").inner_text()
    good = [ln.strip() for ln in body.splitlines() if "31 день" in ln]
    bad31 = [ln.strip() for ln in body.splitlines() if "31 дней" in ln]
    rec.check("plan-31-labels", bool(good) and not bad31,
              f"H1 «{h1}»; «31 день»: {good[:3]}; «31 дней»: {bad31[:3]}")
    response = page.request.get(f"{BASE}/pdf?id=63")
    target = Path(".omo/e2e/pdf-accept/menu-63.pdf")
    target.write_bytes(response.body())
    with fitz.open(str(target)) as document:
        pdf_text = "\n".join(p.get_text() for p in document)
    rec.events.append({"label": "PDF 31 день (фрагмент)", "body": pdf_text[:800]})
    rec.check("pdf-31-days", "31 день" in pdf_text and "31 дней" not in pdf_text,
              f"строки с 31: {[ln for ln in pdf_text.splitlines() if '31' in ln and 'дн' in ln][:4]}")


if __name__ == "__main__":
    run(scenario_20_accepted)
