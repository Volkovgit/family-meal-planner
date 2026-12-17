"""Сценарий 5: семантика анкеты, конфликты версий, порции, замена блюда, печать."""
from __future__ import annotations

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parent))
from harness import BASE, OUT, Recorder, run

WEEK = "2027-W03"


def scenario_semantics(page, rec: Recorder) -> None:
    # Пользовательский режим: замена блюда должна быть доступна
    page.goto(f"{BASE}/plan?week={WEEK}", wait_until="networkidle")
    rec.events.append({
        "label": "замена блюда в пользовательском режиме",
        "mode": page.get_attribute("html", "data-mode"),
        "details_visible": page.locator('details:has(> summary:has-text("Заменить блюдо"))').is_visible(),
    })

    # --- Шаг 2: пропуск очищает желательные продукты
    page.goto(f"{BASE}/survey?week={WEEK}&step=1", wait_until="networkidle")
    page.locator('[data-ingredient-group]').first.click()
    page.click('button[name="action"][value="save"]')
    page.wait_for_load_state("networkidle")
    page.goto(f"{BASE}/survey?week={WEEK}&step=2", wait_until="networkidle")
    chosen = page.locator('input[name="desired_ingredient_ids"]:checked').count()
    page.locator('[data-ingredient-group]').nth(2).click()
    page.click('button[name="action"][value="next"]')
    page.wait_for_load_state("networkidle")
    page.goto(f"{BASE}/survey?week={WEEK}&step=2", wait_until="networkidle")
    after_next = page.locator('input[name="desired_ingredient_ids"]:checked').count()
    page.click('button[name="action"][value="skip"]')
    page.wait_for_load_state("networkidle")
    page.goto(f"{BASE}/survey?week={WEEK}&step=2", wait_until="networkidle")
    after_skip = page.locator('input[name="desired_ingredient_ids"]:checked').count()
    rec.events.append({"label": "желательные продукты", "before": chosen,
                       "after_next": after_next, "after_skip": after_skip})

    # --- Смена периода на шаге 3 при существующей анкете
    page.goto(f"{BASE}/survey?week={WEEK}&step=3", wait_until="networkidle")
    page.fill('[name="start_date"]', "2027-02-01")
    page.select_option('[name="duration_days"]', "7")
    page.click('button[name="action"][value="generate"]')
    page.wait_for_load_state("networkidle")
    rec.events.append({"label": "смена периода на занятый",
                       "status": rec.navigations[-1]["status"] if rec.navigations else None,
                       "h1": page.locator("h1:visible").first.inner_text()
                       if page.locator("h1:visible").count() else None,
                       "main": page.locator("main").inner_text()[:500]})

    # --- Устаревшая версия формы (двойная отправка)
    page.goto(f"{BASE}/setup", wait_until="networkidle")
    token = page.locator('input[name="csrf_token"]').first.input_value()
    old_version = page.locator('input[name="version"]').first.input_value()
    form_data = page.evaluate(
        """() => {
            const f = document.querySelector('form[action="/setup"]');
            const data = new URLSearchParams(new FormData(f));
            return data.toString();
        }""")
    status1 = page.evaluate(
        """async (body) => {
            const r = await fetch('/setup', {method:'POST',
              headers:{'Content-Type':'application/x-www-form-urlencoded'}, body});
            return r.status;
        }""", form_data)
    status2 = page.evaluate(
        """async (body) => {
            const r = await fetch('/setup', {method:'POST',
              headers:{'Content-Type':'application/x-www-form-urlencoded'}, body});
            return r.status + ' ' + (await r.text()).slice(0, 200);
        }""", form_data)
    rec.events.append({"label": "двойная отправка формы семьи",
                       "version_used": old_version, "first": status1, "second": status2[:300]})

    # --- Галочка покупки: устаревшее состояние
    page.goto(f"{BASE}/shopping?week={WEEK}", wait_until="networkidle")
    form = page.locator("form.shopping-check").first
    body = form.evaluate(
        """f => new URLSearchParams(new FormData(f)).toString()""")
    # Отправляем дважды: второй раз «previous» уже не совпадает
    r1 = page.evaluate(
        """async (b) => (await fetch('/shopping/check', {method:'POST',
            headers:{'Content-Type':'application/x-www-form-urlencoded'}, body:b})).status""", body)
    rec.events.append({"label": "галочка покупки: первая отправка", "status": r1})
    page.goto(f"{BASE}/shopping?week={WEEK}", wait_until="networkidle")
    # Проверяем, что чекбокс сохранён
    checked = page.locator('input[name="bought"]:checked').count()
    rec.events.append({"label": "галочка сохранена после перезагрузки", "checked": checked})

    # --- Замена блюда на рецепт другого приёма пищи
    page.goto(f"{BASE}/plan?week={WEEK}", wait_until="networkidle")
    page.evaluate("""() => {
        for (const d of document.querySelectorAll('details')) {
            const s = d.querySelector(':scope > summary');
            if (s && s.textContent.includes('Заменить блюдо')) d.open = true;
        }
    }""")
    replace = page.locator('form[action="/replace"]')
    options = replace.locator('select[name="recipe_id"] option')
    labels = [options.nth(i).inner_text() for i in range(options.count())]
    breakfast_only = [i for i, text in enumerate(labels) if text.rstrip().endswith("/ zavtrak")]
    rec.events.append({"label": "замена: рецепты только-завтрак доступны для ужина",
                       "breakfast_only_count": len(breakfast_only),
                       "total": len(labels)})
    replace.locator('select[name="day"]').select_option("0")
    replace.locator('select[name="meal"]').select_option("uzhin")
    if breakfast_only:
        replace.locator('select[name="recipe_id"]').select_option(index=breakfast_only[0])
    replace.locator('button:has-text("Проверить замену")').click()
    page.wait_for_load_state("networkidle")
    rec.events.append({"label": "замена завтраком на ужин",
                       "status": rec.navigations[-1]["status"] if rec.navigations else None,
                       "h1": page.locator("h1:visible").first.inner_text()
                       if page.locator("h1:visible").count() else None,
                       "main": page.locator("main").inner_text()[:1200]})
    rec.screenshot(page, "замена-завтрак-на-ужин")

    # --- Печать: экранная версия против print
    page.goto(f"{BASE}/plan?week={WEEK}", wait_until="networkidle")
    page.emulate_media(media="print")
    rec.events.append({"label": "печать: скрыты ли кнопки", **page.evaluate(
        "() => ({buttons: [...document.querySelectorAll('button,.btn')]"
        ".filter(el => getComputedStyle(el).display !== 'none').length,"
        " actions: [...document.querySelectorAll('.actions')]"
        ".filter(el => getComputedStyle(el).display !== 'none').length})")})
    page.emulate_media(media="screen")

    # --- Клавиатурная навигация
    page.goto(f"{BASE}/", wait_until="networkidle")
    page.keyboard.press("Tab")
    rec.events.append({"label": "первый Tab", "focused": page.evaluate(
        "() => document.activeElement && (document.activeElement.className || document.activeElement.tagName)"
        " + ' :: ' + (document.activeElement.textContent || '').slice(0, 40)")})

    # --- Заголовки страницы меню
    page.goto(f"{BASE}/plan?week={WEEK}", wait_until="networkidle")
    rec.events.append({"label": "структура заголовков меню",
                       "headings": page.locator("h1,h2,h3").all_inner_texts()[:15]})
    # --- Альтернативные тексты картинок/иконок
    rec.events.append({"label": "изображения без alt", "count": page.evaluate(
        "() => [...document.images].filter(i => !i.alt).length")})
    # --- Язык и title
    rec.events.append({"label": "мета", "lang": page.get_attribute("html", "lang"),
                       "title": page.title(), "viewport": page.evaluate(
                           "() => document.querySelector('meta[name=viewport]')?.content")})


if __name__ == "__main__":
    run(scenario_semantics)
