"""E2E-02c: попытка получить честный таймаут (31 день, no_repeat=14, 2 участника)."""
from __future__ import annotations

import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parent))
from alib import BASE, Recorder, open_week, run, setup_family  # noqa: E402


def scenario_02_timeout_real(page, rec: Recorder) -> None:
    checked = setup_family(page, [("Маша", "2400"), ("Петя", "2600")], no_repeat="14")
    open_week(page, "2033-W20")
    page.click('button[name="action"][value="next"]')
    page.wait_for_load_state("networkidle")
    page.click('button[name="action"][value="skip"]')
    page.wait_for_load_state("networkidle")
    page.fill('[name="start_date"]', "2033-05-16")
    page.select_option('[name="duration_days"]', "31")
    started = time.time()
    page.click('button[name="action"][value="generate"]')
    page.wait_for_load_state("networkidle", timeout=900000)
    elapsed = round(time.time() - started, 1)
    page.wait_for_timeout(300)
    h1 = page.locator("h1").first.inner_text().strip()
    body = page.locator("main").inner_text()
    status = page.locator("p.status").first.inner_text().strip()
    notice = page.locator("section.notice[role=alert] h2")
    notice_text = notice.first.inner_text().strip() if notice.count() else ""
    has_retry = page.locator('button:has-text("Повторить расчёт")').count() > 0
    has_accept = page.locator('form[action="/accept"] button').count() > 0
    rec.step("результат 31 день / no_repeat=14", page, body_limit=3000)
    rec.shot(page, "31-день-таймаут-попытка")
    timed = "прерван по времени" in h1
    rec.check("timeout-real-screen", (timed and "из 93" in notice_text and has_retry and not has_accept)
              if timed else (not has_accept and has_retry),
              f"инструментов: {checked}; время {elapsed} с; H1 «{h1}»; статус «{status}»; "
              f"плашка «{notice_text}»; «Повторить расчёт»: {has_retry}; «Принять»: {has_accept}")


if __name__ == "__main__":
    run(scenario_02_timeout_real)
