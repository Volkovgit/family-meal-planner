"""Диагностика галочек покупок: где именно ломается селектор, и сохраняется ли состояние."""
from __future__ import annotations

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parent))
import bhelpers  # noqa: E402
from bhelpers import BASE, record, shot  # noqa: E402

WEEK = "2031-W07"


def scenario_shopping_diag(page, rec) -> None:
    page.goto(f"{BASE}/shopping?week={WEEK}", wait_until="networkidle")
    rec.events.append({"label": "начальное состояние", "checked":
                       page.locator('input[name="bought"]:checked').count()})

    # берём первую форму и отмечаем
    form = page.locator("form.shopping-check").nth(2)
    name = form.locator("..").locator(".shopping-name").inner_text()
    form.locator('input[name="bought"]').check()
    form.locator("button").click()
    page.wait_for_load_state("networkidle")
    record(page, rec, "после отметки")
    shot(page, rec, "галочка-после-клика")

    page.reload(wait_until="networkidle")
    checked = page.locator('input[name="bought"]:checked')
    rec.events.append({"label": "после перезагрузки", "checked_count": checked.count(),
                       "позиция": name})
    # какие формы содержат чекбокс?
    diag = page.evaluate("""() => {
        const inputs = Array.from(document.querySelectorAll('input[name="bought"]'));
        const checkedInputs = inputs.filter(i => i.checked);
        return {
            total: inputs.length,
            checked: checkedInputs.length,
            checkedNames: checkedInputs.map(i => i.closest('article')?.querySelector('.shopping-name')?.textContent),
            checkedFormButton: checkedInputs.map(i => {
                const f = i.closest('form');
                return f ? {button: !!f.querySelector('button'), html: f.outerHTML.slice(0, 200)} : null;
            }),
            selectorCount: document.querySelectorAll('form.shopping-check:has(input[name="bought"]:checked)').length,
        };
    }""")
    rec.events.append({"label": "диагностика DOM после перезагрузки", "data": diag})

    # снимаем галочку через прямую форму по aria-label
    target = page.locator('input[name="bought"]:checked').first
    label = target.get_attribute("aria-label")
    form2 = page.locator(f'input[aria-label="{label}"]').locator("xpath=ancestor::form[1]")
    form2.locator('input[name="bought"]').uncheck()
    form2.locator("button").click()
    page.wait_for_load_state("networkidle")
    page.reload(wait_until="networkidle")
    rec.events.append({"label": "после снятия галочки", "checked":
                       page.locator('input[name="bought"]:checked').count(),
                       "позиция": label})
    shot(page, rec, "галочка-снята")


if __name__ == "__main__":
    bhelpers.run(scenario_shopping_diag)