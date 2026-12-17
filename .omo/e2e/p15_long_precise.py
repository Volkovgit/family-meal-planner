"""Кейс 2: точный замер генерации 31 дня на полной БД (две попытки) + что видит пользователь."""
from __future__ import annotations

import json
import subprocess
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parent))
import bhelpers  # noqa: E402
from bhelpers import BASE, OUT, record, shot  # noqa: E402


def log_tail() -> list[str]:
    path = Path(".omo/e2e/logs2/mp.log")
    text = path.read_text(encoding="utf-8", errors="replace").splitlines()
    return text[-8:]


def try_period(page, rec, week: str, duration: int, start: str, tag: str) -> dict:
    page.goto(f"{BASE}/?week={week}", wait_until="networkidle")
    page.locator('#new-calculation button[type="submit"]').click()
    page.wait_for_load_state("networkidle")
    page.wait_for_selector('form[action^="/survey/"]')
    page.click('button[name="action"][value="next"]')
    page.wait_for_load_state("networkidle")
    page.click('button[name="action"][value="skip"]')
    page.wait_for_load_state("networkidle")
    page.fill('[name="start_date"]', start)
    page.select_option('[name="duration_days"]', str(duration))
    started = time.time()
    page.locator('button[name="action"][value="generate"]').click(timeout=300000)
    page.wait_for_load_state("networkidle", timeout=300000)
    elapsed = round(time.time() - started, 2)
    info = {
        "tag": tag, "week": week, "duration": duration, "elapsed_s": elapsed,
        "url": page.url,
        "h1": page.locator("h1:visible").first.inner_text(),
        "status": page.locator("p.status").first.inner_text()
        if page.locator("p.status").count() else "<нет>",
        "reasons": [li.inner_text() for li in page.locator("section.card li.warn").all()][:5],
        "accept": page.locator('form[action="/accept"] button').count(),
        "log": log_tail(),
    }
    record(page, rec, f"КЕЙС 2 {tag}", {k: info[k] for k in ("elapsed_s", "status", "reasons")})
    shot(page, rec, f"КЕЙС2-{tag}")
    return info


def scenario_long_precise(page, rec) -> None:
    page.goto(f"{BASE}/", wait_until="networkidle")
    page.locator('[data-mode-choice="admin"]').click()
    results = []
    results.append(try_period(page, rec, "2033-05-01-P31", 31, "2033-05-01", "31-день-попытка-1"))
    results.append(try_period(page, rec, "2033-07-01-P31", 31, "2033-07-01", "31-день-попытка-2"))
    results.append(try_period(page, rec, "2033-W37", 7, "2033-09-12", "7-дней-контроль"))
    (OUT / "long-period-precise.json").write_text(
        json.dumps(results, ensure_ascii=False, indent=2), encoding="utf-8")
    rec.events.append({"label": "ИТОГ КЕЙС 2", "итоги": [
        {k: r[k] for k in ("tag", "elapsed_s", "status", "accept")} for r in results]})


if __name__ == "__main__":
    bhelpers.run(scenario_long_precise)