"""E2E-01: три пресета кухонной техники → сохранение → меню на 7 дней → принятие."""
from __future__ import annotations

import sys
from datetime import date
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parent))
from alib import (BASE, Recorder, accept_if_possible, open_week, run,  # noqa: E402
                  setup_family, survey_to_result)

PRESETS = [("Базовая кухня", "2027-W10"), ("С духовкой", "2027-W11"), ("Минимум", "2027-W12")]


def monday(week_key: str) -> date:
    year, week = week_key.split("-W")
    return date.fromisocalendar(int(year), int(week), 1)


def scenario_01(page, rec: Recorder) -> None:
    for preset, week in PRESETS:
        checked = setup_family(page, [("Маша", "2000"), ("Петя", "2400")],
                               preset=preset, no_repeat="3")
        rec.step(f"семья сохранена после пресета «{preset}»", page, body_limit=600)
        open_week(page, week)
        elapsed = survey_to_result(page, start=monday(week), duration=7)
        h1 = page.locator("h1").first.inner_text().strip()
        body = page.locator("main").inner_text()
        slots = next((ln.strip() for ln in body.splitlines() if "Заполнено" in ln), "")
        status = page.locator("p.status").first.inner_text().strip()
        rec.step(f"результат 7 дней ({preset})", page, body_limit=2500)
        has_accept = page.locator('form[action="/accept"] button').count() > 0
        if has_accept:
            accepted = accept_if_possible(page)
            accepted_status = page.locator("p.status").first.inner_text().strip()
            rec.step(f"принятое меню ({preset})", page, body_limit=800)
            rec.check(f"menu-{preset}", "Меню" in accepted,
                      f"инструментов после пресета: {checked}; H1 результата: «{h1}»; {slots}; "
                      f"статус: «{status}»; время {elapsed} с; принято: «{accepted}» / «{accepted_status}»")
        else:
            reasons = [ln.strip() for ln in body.splitlines()
                       if "причин" in ln.lower() or "ингредиент" in ln or "техник" in ln]
            rec.shot(page, f"нет-принятия-{preset}")
            rec.check(f"menu-{preset}", False,
                      f"кнопки «Принять» нет. H1: «{h1}»; {slots}; статус: «{status}»; "
                      f"причины: {reasons[:3]}")


if __name__ == "__main__":
    run(scenario_01)
