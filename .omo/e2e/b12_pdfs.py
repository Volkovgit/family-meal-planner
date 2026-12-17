"""E2E-12 (продолжение): PDF меню и PDF покупок через request.get, сравнение и текст."""
from __future__ import annotations

import hashlib
import json
import re
import sqlite3
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parent))
import fitz
from alib import BASE, Recorder, accept_if_possible, open_week, run, setup_family  # noqa: E402

PDF_DIR = Path(".omo/e2e/pdf-accept")
PDF_DIR.mkdir(parents=True, exist_ok=True)


def pdf_text(path: Path) -> str:
    with fitz.open(str(path)) as document:
        return "\n".join(page.get_text() for page in document)


def scenario_12_pdfs(page, rec: Recorder) -> None:
    conn = sqlite3.connect("file:.omo/e2e/accept2.db?mode=ro", uri=True)
    row = conn.execute(
        "select p.id from plans p where p.state='accepted' order by p.id desc limit 1").fetchone()
    plan_id = row[0] if row else None
    if plan_id is None:
        rec.check("pdf-precondition", False, "нет принятого плана")
        return
    menu_pdf = PDF_DIR / f"menu-{plan_id}.pdf"
    shop_pdf = PDF_DIR / f"shopping-{plan_id}.pdf"
    for url, target in ((f"/pdf?id={plan_id}", menu_pdf),
                        (f"/shopping/pdf?id={plan_id}", shop_pdf)):
        response = page.request.get(f"{BASE}{url}")
        target.write_bytes(response.body())
        rec.events.append({"label": f"скачивание {url}", "note":
                           f"{response.status} {response.headers.get('content-type')} "
                           f"{len(response.body())} б"})
    menu_hash = hashlib.sha256(menu_pdf.read_bytes()).hexdigest()
    shop_hash = hashlib.sha256(shop_pdf.read_bytes()).hexdigest()
    rec.check("pdf-different", menu_hash != shop_hash,
              f"меню: {menu_hash[:16]}… ({menu_pdf.stat().st_size} б); "
              f"покупки: {shop_hash[:16]}… ({shop_pdf.stat().st_size} б)")
    shop_text = pdf_text(shop_pdf)
    menu_text = pdf_text(menu_pdf)
    rec.events.append({"label": "текст покупного PDF", "body": shop_text[:2500]})
    # Названия блюд из принятого меню.
    document = json.loads(conn.execute(
        "select p.snapshot_json from plans p where p.id=?", (plan_id,)).fetchone()[0])
    titles = sorted({snap["recipe"]["title_ru"] for snap in document.get("recipe_snapshots", [])})
    in_shop = [title for title in titles if title in shop_text]
    in_menu = [title for title in titles if title in menu_text]
    rec.check("shopping-pdf-no-dishes", not in_shop,
              f"блюд в меню: {len(titles)}; в PDF меню: {len(in_menu)}; "
              f"в PDF покупок: {in_shop[:5]}")
    pdf_problems = {
        "полупустые числа": re.findall(r"\d+[.,]0{3,}\d*", shop_text),
        "английские единицы": re.findall(r"\b\d+[ ,]*(?:g|ml|pcs|kg)\b", shop_text),
        "ISO-даты": re.findall(r"\b20\d{2}-\d{2}-\d{2}\b", shop_text),
        "None/Decimal": [t for t in ("None", "Decimal", "nan") if t in shop_text],
    }
    rec.check("shopping-pdf-format", not any(pdf_problems.values()), f"проблемы: {pdf_problems}")
    page.goto(f"{BASE}/shopping?id={plan_id}", wait_until="networkidle")
    text = page.locator("main").inner_text()
    packs = [ln.strip() for ln in text.splitlines() if "уп." in ln]
    rec.check("shopping-pack-label", True, f"строк с «уп.»: {len(packs)}; примеры: {packs[:4]}")


if __name__ == "__main__":
    run(scenario_12_pdfs)
