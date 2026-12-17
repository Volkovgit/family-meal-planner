"""E2E-20/22: формы слова «порция» на принятых планах; навигация «Меню» vs «Покупки»."""
from __future__ import annotations

import json
import re
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parent))
from alib import BASE, Recorder, run  # noqa: E402

PORTION = re.compile(r"(\d+(?:,\d+)?)\u00a0?(порция|порции|порций)")


def expected_word(amount: str) -> str:
    whole = amount.split(",")[0]
    number = int(whole)
    if number % 100 in (11, 12, 13, 14):
        return "порций"
    last = number % 10
    if last == 1:
        return "порция"
    if last in (2, 3, 4):
        return "порции"
    return "порций"


def scenario_20_forms(page, rec: Recorder) -> None:
    for plan_id in (49, 63, 8, 66):
        page.goto(f"{BASE}/plan?id={plan_id}", wait_until="networkidle")
        for details in page.locator("details").filter(
                has=page.locator("summary:text-is('Порции для семьи')")).all():
            if not details.get_attribute("open"):
                details.locator("summary").first.click()
        page.wait_for_timeout(150)
        text = "\n".join(page.locator(".day-card").all_inner_texts())
        forms = {}
        for amount, word in PORTION.findall(text):
            if "," in amount:
                continue
            forms.setdefault(word, 0)
            forms[word] += 1
        wrong = [(a, w) for a, w in PORTION.findall(text)
                 if "," not in a and w != expected_word(a)]
        rec.check(f"portions-plan-{plan_id}", not wrong,
                  f"формы: {forms}; ошибки: {wrong[:5]}")


def scenario_22_nav(page, rec: Recorder) -> None:
    page.goto(f"{BASE}/plan?id=49", wait_until="networkidle")
    nav = page.evaluate(
        "() => Array.from(document.querySelectorAll('header nav a'))"
        ".map(a => ({text: a.textContent.trim(), href: a.getAttribute('href')}))")
    rec.events.append({"label": "навигация на принятом меню", "note": nav})
    menu = next((a for a in nav if a["text"].startswith("🍽️")), None)
    shop = next((a for a in nav if a["text"].startswith("🛒")), None)
    survey = next((a for a in nav if a["text"].startswith("📝")), None)
    rec.check("nav-distinct", menu and shop and menu["href"] != shop["href"],
              f"«Меню» → {menu and menu['href']}; «Покупки» → {shop and shop['href']}")
    for name, link in (("меню", menu), ("покупки", shop), ("анкета", survey)):
        if not link or not link["href"].startswith("/"):
            rec.check(f"nav-{name}", False, f"ссылка: {link}")
            continue
        response = page.goto(f"{BASE}{link['href']}", wait_until="networkidle")
        h1 = page.locator("h1").first.inner_text().strip()
        rec.check(f"nav-{name}", response.status == 200, f"{link['href']} → {response.status}; «{h1}»")
    # «Принятое меню» на главной ведёт в меню, не в анкету.
    page.goto(f"{BASE}/", wait_until="networkidle")
    href = page.evaluate(
        "() => { const a = Array.from(document.querySelectorAll('a'))"
        ".find(a => a.textContent.trim() === 'Принятое меню');"
        " return a ? a.getAttribute('href') : null; }")
    rec.check("index-accepted-link", href is not None and href.startswith("/plan"),
              f"ссылка «Принятое меню»: {href}")


def main() -> None:
    from alib import run as run_scenario
    run_scenario(scenario_20_forms)
    run_scenario(scenario_22_nav)


if __name__ == "__main__":
    main()
