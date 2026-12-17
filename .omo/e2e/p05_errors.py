"""Кейс 4 и 8: страницы ошибок, сырые тексты, битые URL, конфликт версий, навигация и шаги анкеты."""
from __future__ import annotations

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parent))
import bhelpers  # noqa: E402
from bhelpers import BASE, record, shot  # noqa: E402


def probe_url(page, rec, url: str, label: str) -> None:
    try:
        response = page.goto(url, wait_until="networkidle")
        status = response.status if response else None
    except Exception as exc:  # noqa: BLE001
        rec.events.append({"label": label, "url": url, "error": repr(exc)[:300]})
        return
    record(page, rec, label, {"http_status": status})
    if status and status >= 400:
        shot(page, rec, label)


def scenario_errors(page, rec) -> None:
    page.goto(f"{BASE}/", wait_until="networkidle")
    page.locator('[data-mode-choice="admin"]').click()

    # --- битые URL
    probe_url(page, rec, f"{BASE}/?week=плохой-ключ", "URL: week=плохой-ключ")
    probe_url(page, rec, f"{BASE}/?week=2026-W99", "URL: week=2026-W99")
    probe_url(page, rec, f"{BASE}/?week=2026-W49-P77", "URL: week=2026-W49-P77")
    probe_url(page, rec, f"{BASE}/catalog/nope", "URL: /catalog/nope (GET)")
    probe_url(page, rec, f"{BASE}/plan?id=99999", "URL: /plan?id=99999")
    probe_url(page, rec, f"{BASE}/preview?id=99999", "URL: /preview?id=99999")
    probe_url(page, rec, f"{BASE}/shopping?id=99999", "URL: /shopping?id=99999")
    probe_url(page, rec, f"{BASE}/survey?week=2099-W01", "URL: /survey?week=2099-W01")
    probe_url(page, rec, f"{BASE}/survey?week=2026-W49&step=9", "URL: /survey?step=9")
    probe_url(page, rec, f"{BASE}/pdf?id=99999", "URL: /pdf?id=99999")
    probe_url(page, rec, f"{BASE}/plan?id=abc", "URL: /plan?id=abc")

    # --- конфликт версий профиля: две вкладки
    tab1 = page
    tab1.goto(f"{BASE}/setup", wait_until="networkidle")
    tab2 = tab1.context.new_page()
    tab2.goto(f"{BASE}/setup", wait_until="networkidle")
    tab1.fill('[name="no_repeat_days"]', "3")
    tab1.click('button:has-text("Сохранить семью")')
    tab1.wait_for_load_state("networkidle")
    record(tab1, rec, "первая вкладка: семья сохранена (no_repeat=3)")
    tab2.fill('[name="no_repeat_days"]', "4")
    response = None
    tab2.click('button:has-text("Сохранить семью")')
    tab2.wait_for_load_state("networkidle")
    record(tab2, rec, "вторая вкладка: устаревшая форма отправлена")
    shot(tab2, rec, "конфликт-версий-профиля")
    tab2.close()

    # --- 409 при принятии устаревшего черновика
    tab1.goto(f"{BASE}/", wait_until="networkidle")
    draft_links = tab1.locator('#saved-weeks a:has-text("Черновик")')
    rec.events.append({"label": "черновиков в истории", "count": draft_links.count()})
    if draft_links.count():
        href = draft_links.first.get_attribute("href")
        tab1.goto(f"{BASE}{href}", wait_until="networkidle")
        record(tab1, rec, "открыт черновик из истории")
        accept = tab1.locator('form[action="/accept"] button')
        rec.events.append({"label": "кнопка принятия в черновике", "count": accept.count()})

    # --- навигация: дубли ссылок и индикатор шага
    tab1.goto(f"{BASE}/?week=2040-W10", wait_until="networkidle")
    nav = tab1.locator("nav[aria-label='Основная навигация'] a")
    links = [(nav.nth(i).inner_text(), nav.nth(i).get_attribute("href")) for i in range(nav.count())]
    rec.events.append({"label": "ссылки основной навигации (неделя без плана)", "links": links})
    shot(tab1, rec, "навигация-дубли")

    tab1.goto(f"{BASE}/survey?week=2026-W49", wait_until="networkidle")
    indicator = tab1.evaluate("""() => {
        const items = Array.from(document.querySelectorAll('.step-list li'));
        return items.map(li => {
            const cs = getComputedStyle(li);
            return {text: li.textContent, aria: li.getAttribute('aria-current'),
                    fontWeight: cs.fontWeight, color: cs.color, textDecoration: cs.textDecorationLine,
                    borderBottom: cs.borderBottom, background: cs.backgroundColor};
        });
    }""")
    rec.events.append({"label": "вид шагов анкеты (шаг 1)", "steps": indicator})
    shot(tab1, rec, "анкета-шаг1")

    # --- повтор фразы на одной странице
    for url, label in [(f"{BASE}/?week=2040-W10", "главная"),
                       (f"{BASE}/survey?week=2026-W49&step=3", "анкета шаг 3")]:
        tab1.goto(url, wait_until="networkidle")
        text = tab1.locator("main").inner_text()
        count = text.count("Принятое меню останется прежним до принятия нового варианта")
        rec.events.append({"label": f"повтор фразы: {label}", "count": count})

    tab1.goto(f"{BASE}/plan?week=2027-W03", wait_until="networkidle")
    text = tab1.locator("main").inner_text()
    rec.events.append({"label": "повтор фразы: план",
                       "count": text.count("Принятое меню останется прежним до принятия нового варианта")})


if __name__ == "__main__":
    bhelpers.run(scenario_errors)
