"""Recheck R1: заголовки страниц ошибок без литерала None (UI, реальный браузер)."""
from __future__ import annotations

import json
import re
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parent))
from playwright.sync_api import TimeoutError as PWTimeout, sync_playwright  # noqa: E402

BASE = "http://127.0.0.1:8016"
OUT = Path(".omo/e2e")
SHOTS = OUT / "shots-recheck"
SHOTS.mkdir(parents=True, exist_ok=True)

BAD_INGREDIENT = """{
  "schema_version": 1,
  "id": 0,
  "name": "   ",
  "unit": "g",
  "department": "ягоды",
  "aliases": [],
  "allergens": [],
  "composition_reviewed": false,
  "purchase_policy": {"kind": "buy", "reason": null},
  "nutrition_per_100g": null,
  "density_g_per_ml": null,
  "grams_per_piece": null,
  "source_notes": null
}"""

results: list[dict] = []


def snapshot(page, label: str) -> dict:
    h1 = page.locator("h1").first.inner_text().strip()
    title = page.title()
    html = page.content()
    main = page.locator("main").inner_text()
    return {"label": label, "url": page.url, "h1": h1, "title": title,
            "html_has_none": bool(re.search(r"(?<![\w.-])None(?![\w.-])", html)),
            "main": main[:1200]}


def record(page, label: str, ok: bool, detail: str) -> None:
    data = snapshot(page, label)
    page.screenshot(path=str(SHOTS / f"r1-{len(results):02d}-{re.sub(r'[^0-9a-zA-Zа-яА-Я_-]+', '-', label)[:40]}.png"),
                    full_page=True)
    results.append({**data, "ok": ok, "detail": detail})
    print(f"\n[{('OK' if ok else 'ДЕФЕКТ')}] {label} {data['url']}")
    print(f"   h1=<{data['h1']}>")
    print(f"   <title>=<{data['title']}>")
    print(f"   None в HTML: {data['html_has_none']}")
    print(f"   {detail}")


def main() -> None:
    with sync_playwright() as pw:
        browser = pw.chromium.launch()
        ctx = browser.new_context(viewport={"width": 1280, "height": 1000}, locale="ru-RU")
        page = ctx.new_page()
        page.set_default_timeout(60000)

        # 1) 400: пустое имя ингредиента
        page.goto(f"{BASE}/catalog", wait_until="networkidle")
        page.locator('[data-mode-choice="admin"]').click()
        page.wait_for_timeout(200)
        add = page.locator("details").filter(has=page.locator("summary:text-is('Добавить: Ингредиенты')"))
        if add.count() and not add.first.get_attribute("open"):
            add.first.locator("summary").first.click()
            page.wait_for_timeout(100)
        form = page.locator(
            'details:has(summary:text-is("Добавить: Ингредиенты")) form[action="/catalog/ingredient"]')
        form.locator('textarea[name="document"]').fill(BAD_INGREDIENT)
        with page.expect_navigation(wait_until="networkidle"):
            form.locator('button[value="save"]').click()
        ok = page.locator("h1").first.inner_text().strip() == "Не удалось выполнить действие" \
            and "None" not in page.title()
        record(page, "400 пустое имя ингредиента", ok,
               'ожидали 400 + h1 «Не удалось выполнить действие», без «None» в <h1>/<title>')

        # 2) 409: две «вкладки» настройки семью, сохраняем сначала в одной, потом устаревшую в другой
        page.goto(f"{BASE}/setup", wait_until="networkidle")
        first = ctx.pages[0]
        second = ctx.new_page()
        second.set_default_timeout(60000)
        second.goto(f"{BASE}/setup", wait_until="networkidle")
        # В первой сохраняем с добавленным членом (изменит версию)
        rows = first.locator(".member-row")
        first.click("#add-member")
        row = first.locator(".member-row").last
        row.locator('[name="member_label"]').fill("Проверка")
        row.locator('[name="member_kcal"]').fill("2100")
        first.locator('form[action="/setup"] .actions button:has-text("Сохранить семью")').click()
        first.wait_for_load_state("networkidle")
        first_h1 = first.locator("h1").first.inner_text().strip()
        # Во второй — устаревшая версия
        second.locator('form[action="/setup"] .actions button:has-text("Сохранить семью")').click()
        try:
            second.wait_for_load_state("networkidle")
        except PWTimeout:
            pass
        h1 = second.locator("h1").first.inner_text().strip()
        title = second.title()
        ok = h1 == "Данные изменились" and "None" not in title and "None" not in h1
        record(second, "409 устаревшая версия анкеты", ok,
               f'первая вкладка: h1 <{first_h1}>; вторая: ожидали 409 «Данные изменились»')

        # 3) 404: несуществующий адрес
        resp = page.goto(f"{BASE}/nope", wait_until="networkidle")
        status = resp.status if resp else None
        h1 = page.locator("h1").first.inner_text().strip()
        ok = status == 404 and h1 == "Не найдено" and "None" not in page.title()
        record(page, "404 несуществующий адрес", ok, f"HTTP {status}; ожидали h1 «Не найдено»")

        # 4) /preview?id=99999
        resp = page.goto(f"{BASE}/preview?id=99999", wait_until="networkidle")
        status = resp.status if resp else None
        data_ok = "None" not in page.content()
        record(page, "/preview?id=99999", data_ok and status in (400, 404),
               f"HTTP {status}; ищем «None» в HTML")

        # 5) /shopping?id=99999
        resp = page.goto(f"{BASE}/shopping?id=99999", wait_until="networkidle")
        status = resp.status if resp else None
        data_ok = "None" not in page.content()
        record(page, "/shopping?id=99999", data_ok and status in (400, 404),
               f"HTTP {status}; ищем «None» в HTML")

        browser.close()

    (OUT / "recheck-r1.json").write_text(json.dumps(results, ensure_ascii=False, indent=2),
                                         encoding="utf-8")
    print("\n===== ИТОГ R1 =====")
    defects = [r for r in results if not r["ok"]]
    for r in results:
        print(f"  [{'OK' if r['ok'] else 'ДЕФЕКТ'}] {r['label']}: h1=<{r['h1']}> title=<{r['title']}>")
    print(f"дефектов: {len(defects)}")


if __name__ == "__main__":
    main()
