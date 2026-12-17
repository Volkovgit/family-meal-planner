"""E2E-02b: экран «Расчёт прерван по времени» при искусственно малом бюджете (порт 8015)."""
from __future__ import annotations

import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parent))
from alib import BASE as BASE_DEFAULT, Recorder, open_week, run, setup_family  # noqa: E402

BASE = "http://127.0.0.1:8015"


def scenario_02_timeout(page, rec: Recorder) -> None:
    setup_family(page, [("Маша", "1400"), ("Петя", "1600")], no_repeat="3")
    page.goto(f"{BASE}/?week=2032-W20", wait_until="networkidle")
    page.locator('#new-calculation button[type="submit"]').click()
    page.wait_for_load_state("networkidle")
    page.click('button[name="action"][value="next"]')
    page.wait_for_load_state("networkidle")
    page.click('button[name="action"][value="skip"]')
    page.wait_for_load_state("networkidle")
    page.fill('[name="start_date"]', "2032-05-10")
    page.select_option('[name="duration_days"]', "7")
    started = time.time()
    page.click('button[name="action"][value="generate"]')
    page.wait_for_load_state("networkidle", timeout=300000)
    elapsed = round(time.time() - started, 1)
    page.wait_for_timeout(300)
    h1 = page.locator("h1").first.inner_text().strip()
    body = page.locator("main").inner_text()
    status = page.locator("p.status").first.inner_text().strip()
    notice = page.locator("section.notice[role=alert] h2")
    notice_text = notice.first.inner_text().strip() if notice.count() else ""
    has_retry = page.locator('button:has-text("Повторить расчёт")').count() > 0
    has_accept = page.locator('form[action="/accept"] button').count() > 0
    rec.step("результат с малым бюджетом", page, body_limit=2500)
    rec.shot(page, "прерван-по-времени")
    timed = "прерван по времени" in h1
    rec.check("timeout-screen", timed and "из 21" in notice_text and has_retry and not has_accept,
              f"время {elapsed} с; H1 «{h1}»; статус «{status}»; плашка «{notice_text}»; "
              f"«Повторить расчёт»: {has_retry}; «Принять»: {has_accept}")
    money = [ln.strip() for ln in body.splitlines() if "₽" in ln]
    odd = [ln for ln in money if any(t in ln for t in ("None", "Decimal", "nan", "inf"))]
    rec.check("timeout-money", not odd, f"строки с ₽: {money[:4]}; подозрительные: {odd}")


def main() -> None:
    import alib

    alib.BASE = BASE
    alib.run(scenario_02_timeout)


if __name__ == "__main__":
    main()
