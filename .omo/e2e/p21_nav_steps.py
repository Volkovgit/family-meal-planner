"""Кейс 8: навигация (дубли), визуальный индикатор шага, повторы формулировок."""
from __future__ import annotations

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parent))
import bhelpers  # noqa: E402
from bhelpers import BASE, record, shot  # noqa: E402


def nav_links(page, label: str, url: str, rec) -> None:
    page.goto(url, wait_until="networkidle")
    data = page.evaluate("""() => Array.from(document.querySelectorAll('header nav a'))
        .map(a => ({text: a.textContent.trim(), href: a.getAttribute('href')}))""")
    dup = {}
    for item in data:
        dup.setdefault(item["href"], []).append(item["text"])
    rec.events.append({"label": f"навигация: {label}", "url": url, "ссылки": data,
                       "одинаковые href": {k: v for k, v in dup.items() if len(v) > 1}})


def steps_style(page, week: str, step: int, rec) -> None:
    page.goto(f"{BASE}/survey?week={week}&step={step}", wait_until="networkidle")
    styles = page.evaluate("""() => Array.from(document.querySelectorAll('.step-list li')).map(li => {
        const cs = getComputedStyle(li);
        return {text: li.textContent.trim(), current: li.getAttribute('aria-current'),
                weight: cs.fontWeight, color: cs.color, decoration: cs.textDecorationLine,
                borderBottom: cs.borderBottomColor + ' ' + cs.borderBottomWidth,
                background: cs.backgroundColor};
    })""")
    eyebrow = page.locator("p.eyebrow").first.inner_text()
    rec.events.append({"label": f"шаг {step}: вид пунктов", "пункты": styles, "eyebrow": eyebrow})
    return styles


def count_phrase(page, url: str, phrase: str) -> int:
    page.goto(url, wait_until="networkidle")
    return page.locator("main").inner_text().count(phrase)


def scenario_nav_and_steps(page, rec) -> None:
    page.goto(f"{BASE}/", wait_until="networkidle")
    page.locator('[data-mode-choice="admin"]').click()

    nav_links(page, "главная (неделя с планом)", f"{BASE}/?week=2031-W07", rec)
    nav_links(page, "главная (неделя без плана)", f"{BASE}/?week=2099-W20", rec)
    nav_links(page, "меню", f"{BASE}/plan?week=2031-W07", rec)
    nav_links(page, "покупки", f"{BASE}/shopping?week=2031-W07", rec)
    nav_links(page, "анкета", f"{BASE}/survey?week=2031-W07", rec)
    nav_links(page, "каталог", f"{BASE}/catalog", rec)

    for step in (1, 2, 3):
        styles = steps_style(page, "2031-W07", step, rec)
    shot(page, rec, "анкета-шаг1")

    phrases = [
        "Принятое меню останется прежним до принятия нового варианта",
        "останется принятым",
        "Принятое меню останется прежним",
        "принятое меню останется",
    ]
    counts = []
    for url in (f"{BASE}/?week=2031-W07", f"{BASE}/survey?week=2031-W07&step=3",
                f"{BASE}/plan?week=2031-W07", f"{BASE}/preview?id=13"):
        page.goto(url, wait_until="networkidle")
        text = page.locator("main").inner_text()
        counts.append({"url": url.split("8012")[-1],
                       "совпадения": {p: text.count(p) for p in phrases if text.count(p)}})
    rec.events.append({"label": "повторы формулировки о принятом меню", "по страницам": counts})

    # масштаб/порции в блоке «Порции для семьи»
    page.goto(f"{BASE}/plan?week=2031-W07", wait_until="networkidle")
    block = page.locator("article.meal-slot details").first
    rec.events.append({"label": "блок порций (админ): сырой текст",
                       "текст": page.locator("article.meal-slot").first.inner_text()[:700]})

    # режим пользователя: видно ли админ-строку
    page.locator('[data-mode-choice="user"]').click()
    page.wait_for_timeout(200)
    visible_admin = page.locator("p.small.admin-only").first.is_visible()
    rec.events.append({"label": "режим пользователя: админ-строка видна", "видна": visible_admin})
    shot(page, rec, "порции-в-режиме-пользователя")


if __name__ == "__main__":
    bhelpers.run(scenario_nav_and_steps)