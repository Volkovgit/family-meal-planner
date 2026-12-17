"""E2E-03/04: «Заменить блюдо» — фильтр по приёму, замена без ручного ввода порций."""
from __future__ import annotations

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parent))
from alib import BASE, Recorder, accept_if_possible, open_week, run, setup_family  # noqa: E402

MEALS = ("zavtrak", "obed", "uzhin")


def recipe_options(page):
    return page.evaluate(
        """() => {
            const select = document.querySelector('form[data-replace-form] select[name=recipe_id]');
            return Array.from(select.options).map(o => ({
                value: o.value, text: o.textContent.trim(), meals: o.dataset.meals,
                disabled: o.disabled, hidden: o.hidden}));
        }"""
    )


def open_replace(page) -> None:
    details = page.locator("details").filter(has=page.locator('summary:text-is("Заменить блюдо")')).first
    if not details.get_attribute("open"):
        details.locator("summary").first.click()
        page.wait_for_timeout(80)
    inner = details.locator("details").first
    inner.locator("summary").first.click()
    page.wait_for_timeout(60)


def scenario_03_replace(page, rec: Recorder) -> None:
    setup_family(page, [("Маша", "1600")], no_repeat="3")
    week = "2029-W14"
    open_week(page, week)
    page.click('button[name="action"][value="next"]')
    page.wait_for_load_state("networkidle")
    page.click('button[name="action"][value="skip"]')
    page.wait_for_load_state("networkidle")
    page.fill('[name="start_date"]', "2029-04-02")
    page.select_option('[name="duration_days"]', "7")
    page.click('button[name="action"][value="generate"]')
    page.wait_for_load_state("networkidle", timeout=600000)
    accepted = accept_if_possible(page)
    rec.step("принятое меню для замены", page, body_limit=700)
    if "Меню" not in accepted:
        rec.check("replace-precondition", False, f"меню не принято: «{accepted}»")
        return

    open_replace(page)
    for meal in MEALS:
        page.select_option('form[data-replace-form] select[name="meal"]', meal)
        page.wait_for_timeout(150)
        options = recipe_options(page)
        enabled = [o for o in options if not o["disabled"] and not o["hidden"]]
        wrong = [o for o in enabled
                 if o["meals"] and meal not in [m.strip() for m in o["meals"].split(",")]]
        rec.check(f"replace-filter-{meal}", not wrong and len(enabled) > 0,
                  f"доступно блюд: {len(enabled)}; блюд другого приёма: "
                  f"{[o['text'][:40] for o in wrong][:3]}; всего опций: {len(options)}")

    page.select_option('form[data-replace-form] select[name="meal"]', "obed")
    page.wait_for_timeout(150)
    options = [o for o in recipe_options(page) if not o["disabled"] and not o["hidden"]]
    rec.events.append({"label": "доступные обеды",
                       "note": ", ".join(f"{o['value']}:{o['text'][:40]}" for o in options[:10])})
    base_url = page.url
    done = 0
    applied = []
    for option in options:
        page.goto(base_url, wait_until="networkidle")
        open_replace(page)
        page.select_option('form[data-replace-form] select[name="meal"]', "obed")
        page.wait_for_timeout(80)
        page.select_option('form[data-replace-form] select[name="day"]', "0")
        page.wait_for_timeout(80)
        page.select_option('form[data-replace-form] select[name="recipe_id"]', option["value"])
        with page.expect_navigation(wait_until="networkidle"):
            page.locator("form[data-replace-form] button").first.click()
        h1 = page.locator("h1").first.inner_text().strip()
        body = page.locator("main").inner_text()
        ok = page.url.startswith(f"{BASE}/preview")
        bad = [t for t in ("portion_rules", "m1=", "m2=", "servings_") if t in body]
        applied.append({"recipe": option["text"][:45], "ok": ok, "h1": h1, "bad": bad,
                        "url_page": page.url})
        rec.step(f"замена обеда: {option['text'][:30]}", page, body_limit=700)
        if ok:
            accept_btn = page.locator('form[action="/accept"] button')
            if accept_btn.count():
                accept_btn.first.click()
                page.wait_for_load_state("networkidle")
                base_url = f"{BASE}/plan?week={week}"
            done += 1
        if done >= 3:
            break
    rec.check("replace-three", done >= 3,
              f"успешных замен без ручного ввода порций: {done}; "
              f"{[(a['ok'], a['h1'][:40], a['bad']) for a in applied]}")
    rec.check("replace-text-clean", not any(a["bad"] for a in applied),
              f"служебные метки в тексте: {[(a['recipe'], a['bad']) for a in applied if a['bad']]}")


if __name__ == "__main__":
    run(scenario_03_replace)
