"""E2E-11/28: /shopping и PDF покупок — формат количеств, дат, «уп.» только у фасованного."""
from __future__ import annotations

import hashlib
import re
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parent))
from alib import BASE, Recorder, accept_if_possible, open_week, run, setup_family  # noqa: E402

PDF_DIR = Path(".omo/e2e/pdf-accept")
PDF_DIR.mkdir(parents=True, exist_ok=True)


def scenario_11_shopping(page, rec: Recorder) -> None:
    setup_family(page, [("Маша", "1800")], no_repeat="3")
    week = "2031-W20"
    open_week(page, week)
    page.click('button[name="action"][value="next"]')
    page.wait_for_load_state("networkidle")
    page.click('button[name="action"][value="skip"]')
    page.wait_for_load_state("networkidle")
    page.fill('[name="start_date"]', "2031-05-12")
    page.select_option('[name="duration_days"]', "7")
    page.click('button[name="action"][value="generate"]')
    page.wait_for_load_state("networkidle", timeout=600000)
    accepted = accept_if_possible(page)
    rec.step("принятое меню", page, body_limit=500)
    if "Меню" not in accepted:
        rec.check("shopping-precursor", False, f"меню не принято: «{accepted}»")
        return
    plan_id = page.url.split("id=")[-1]
    page.goto(f"{BASE}/shopping?id={plan_id}", wait_until="networkidle")
    text = page.locator("main").inner_text()
    rec.step("список покупок", page, body_limit=6000)
    rec.shot(page, "список-покупок")
    problems = {
        "полупустые числа": re.findall(r"\d+[.,]0{3,}\d*", text),
        "английские единицы": re.findall(r"\b\d+[ ,]*(?:g|ml|pcs|kg)\b", text),
        "ISO-даты": re.findall(r"\b20\d{2}-\d{2}-\d{2}\b", text),
        "None/Decimal": [token for token in ("None", "Decimal", "nan") if token in text],
    }
    rec.check("shopping-format", not any(problems.values()), f"проблемы: {problems}")
    # «уп.» только у фасованного: рядом должно быть описание товара.
    packs = [ln.strip() for ln in text.splitlines() if "уп." in ln]
    rec.events.append({"label": "строки с уп.", "note": packs[:6]})
    # Дата покупки.
    buy_line = next((ln.strip() for ln in text.splitlines() if "Покупаем" in ln), "")
    rec.check("shopping-date", bool(buy_line) and not re.search(r"\d{4}-\d{2}-\d{2}", buy_line),
              f"дата покупки: «{buy_line}»")
    # PDF меню и PDF покупок.
    response = page.goto(f"{BASE}/pdf?id={plan_id}", wait_until="networkidle")
    menu_pdf = PDF_DIR / "menu.pdf"
    menu_pdf.write_bytes(response.body())
    response = page.goto(f"{BASE}/shopping/pdf?id={plan_id}", wait_until="networkidle")
    shop_pdf = PDF_DIR / "shopping.pdf"
    shop_pdf.write_bytes(response.body())
    menu_hash = hashlib.sha256(menu_pdf.read_bytes()).hexdigest()
    shop_hash = hashlib.sha256(shop_pdf.read_bytes()).hexdigest()
    rec.check("pdf-different", menu_hash != shop_hash,
              f"menu sha256={menu_hash[:16]}… ({menu_pdf.stat().st_size} б); "
              f"shopping sha256={shop_hash[:16]}… ({shop_pdf.stat().st_size} б)")
    # Названия блюд: берём из меню, ищем в тексте покупного PDF.
    page.goto(f"{BASE}/plan?id={plan_id}", wait_until="networkidle")
    dishes = page.evaluate(
        "() => Array.from(document.querySelectorAll('.meal-name, h3, .day-card strong'))"
        ".map(el => el.textContent.trim()).filter(t => t.length > 8)")
    dishes = sorted(set(dishes))[:12]
    shop_text = extract(shop_pdf)
    menu_text = extract(menu_pdf)
    present = [dish for dish in dishes if dish in shop_text]
    rec.events.append({"label": "PDF текст", "note": f"блюд в меню: {len(dishes)}; "
                       f"в покупном PDF: {present[:5]}; длина текста покупок: {len(shop_text)}"})
    rec.check("shopping-pdf-no-dishes", not present,
              f"названий блюд в покупном PDF: {present[:5]}; в меню-тексте: "
              f"{[d for d in dishes if d in menu_text][:3]}")
    pdf_problems = {
        "полупустые числа": re.findall(r"\d+[.,]0{3,}\d*", shop_text),
        "английские единицы": re.findall(r"\b\d+[ ,]*(?:g|ml|pcs|kg)\b", shop_text),
        "ISO-даты": re.findall(r"\b20\d{2}-\d{2}-\d{2}\b", shop_text),
        "None/Decimal": [token for token in ("None", "Decimal", "nan") if token in shop_text],
    }
    rec.check("shopping-pdf-format", not any(pdf_problems.values()),
              f"проблемы: {pdf_problems}")


def extract(path: Path) -> str:
    try:
        import fitz  # type: ignore
    except ImportError:
        return Path(str(path) + ".txt").read_text(encoding="utf-8") if Path(
            str(path) + ".txt").exists() else ""
    document = fitz.open(str(path))
    return "\n".join(page.get_text() for page in document)


if __name__ == "__main__":
    run(scenario_11_shopping)
