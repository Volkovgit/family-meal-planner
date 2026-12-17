"""E2E-02b: СЌРєСЂР°РЅ В«Р Р°СЃС‡С‘С‚ РїСЂРµСЂРІР°РЅ РїРѕ РІСЂРµРјРµРЅРёВ» РїСЂРё РёСЃРєСѓСЃСЃС‚РІРµРЅРЅРѕ РјР°Р»РѕРј Р±СЋРґР¶РµС‚Рµ (РїРѕСЂС‚ 8015)."""
from __future__ import annotations

import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parent))
from alib import BASE as BASE_DEFAULT, Recorder, open_week, run, setup_family  # noqa: E402

BASE = "http://127.0.0.1:8015"


def scenario_02_timeout(page, rec: Recorder) -> None:
    setup_family(page, [("РњР°С€Р°", "1400"), ("РџРµС‚СЏ", "1600")], no_repeat="3")
    page.goto(f"{BASE}/?week=2032-W21", wait_until="networkidle")
    page.locator('#new-calculation button[type="submit"]').click()
    page.wait_for_load_state("networkidle")
    page.click('button[name="action"][value="next"]')
    page.wait_for_load_state("networkidle")
    page.click('button[name="action"][value="skip"]')
    page.wait_for_load_state("networkidle")
    page.fill('[name="start_date"]', "2032-05-17")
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
    has_retry = page.locator('button:has-text("РџРѕРІС‚РѕСЂРёС‚СЊ СЂР°СЃС‡С‘С‚")').count() > 0
    has_accept = page.locator('form[action="/accept"] button').count() > 0
    rec.step("СЂРµР·СѓР»СЊС‚Р°С‚ СЃ РјР°Р»С‹Рј Р±СЋРґР¶РµС‚РѕРј", page, body_limit=2500)
    rec.shot(page, "РїСЂРµСЂРІР°РЅ-РїРѕ-РІСЂРµРјРµРЅРё")
    timed = "РїСЂРµСЂРІР°РЅ РїРѕ РІСЂРµРјРµРЅРё" in h1
    rec.check("timeout-screen", timed and "РёР· 21" in notice_text and has_retry and not has_accept,
              f"РІСЂРµРјСЏ {elapsed} СЃ; H1 В«{h1}В»; СЃС‚Р°С‚СѓСЃ В«{status}В»; РїР»Р°С€РєР° В«{notice_text}В»; "
              f"В«РџРѕРІС‚РѕСЂРёС‚СЊ СЂР°СЃС‡С‘С‚В»: {has_retry}; В«РџСЂРёРЅСЏС‚СЊВ»: {has_accept}")
    money = [ln.strip() for ln in body.splitlines() if "в‚Ѕ" in ln]
    odd = [ln for ln in money if any(t in ln for t in ("None", "Decimal", "nan", "inf"))]
    rec.check("timeout-money", not odd, f"СЃС‚СЂРѕРєРё СЃ в‚Ѕ: {money[:4]}; РїРѕРґРѕР·СЂРёС‚РµР»СЊРЅС‹Рµ: {odd}")


def main() -> None:
    import alib

    alib.BASE = BASE
    alib.run(scenario_02_timeout)


if __name__ == "__main__":
    main()

