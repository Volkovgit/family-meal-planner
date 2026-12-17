"""Локальные помощники браузерного исследования (порт 8011). Не часть приложения."""
from __future__ import annotations

import json
import os
import re
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parent))

import harness  # noqa: E402
from harness import Recorder  # noqa: E402
from playwright.sync_api import Page, sync_playwright  # noqa: E402

BASE = os.environ.get("E2E_BASE", "http://127.0.0.1:8011")
OUT = Path(".omo/e2e")
SHOTS = OUT / "shots"
SHOTS.mkdir(parents=True, exist_ok=True)


def record(page: Page, rec: Recorder, label: str, extra: dict | None = None) -> None:
    """Снять H1, ключевой текст, статус документа."""
    try:
        h1 = page.locator("h1:visible").first.inner_text(timeout=3000).strip()
    except Exception:
        h1 = "<нет h1>"
    nav = rec.navigations[-1] if rec.navigations else {}
    event = {
        "label": label, "url": page.url, "h1": h1,
        "status": nav.get("status"), "method": nav.get("method"),
        "text": page.locator("main").inner_text()[:4000],
    }
    if extra:
        event.update(extra)
    rec.events.append(event)


def shot(page: Page, rec: Recorder, label: str) -> str:
    safe = re.sub(r"[^a-z0-9а-я_-]+", "-", label.lower())[:50]
    path = SHOTS / f"{rec.name}-{len(rec.events):02d}-{safe}.png"
    page.screenshot(path=str(path), full_page=True)
    rec.events.append({"label": f"скриншот {label}", "file": str(path).replace("\\", "/")})
    return str(path).replace("\\", "/")


def finish_survey(page: Page, *, duration: int = 7, start: str | None = None) -> None:
    page.wait_for_selector('form[action^="/survey/"]')
    page.click('button[name="action"][value="next"]')
    page.wait_for_load_state("networkidle")
    page.click('button[name="action"][value="skip"]')
    page.wait_for_load_state("networkidle")
    if start:
        page.fill('[name="start_date"]', start)
    page.select_option('[name="duration_days"]', str(duration))
    page.click('button[name="action"][value="generate"]')
    page.wait_for_load_state("networkidle", timeout=240000)


def open_week(page: Page, week: str) -> None:
    page.goto(f"{BASE}/?week={week}", wait_until="networkidle")
    page.locator('#new-calculation button[type="submit"]').click()
    page.wait_for_load_state("networkidle")


def run(fn) -> None:
    name = fn.__name__
    with sync_playwright() as pw:
        browser = pw.chromium.launch()
        context = browser.new_context(viewport={"width": 1440, "height": 1000}, locale="ru-RU")
        page = context.new_page()
        rec = Recorder(name)
        rec.attach(page)
        try:
            fn(page, rec)
        except Exception as exc:  # noqa: BLE001
            rec.events.append({"label": "ERROR", "url": page.url, "error": repr(exc)[:3000]})
            try:
                shot(page, rec, "ошибка-сценария")
            except Exception:
                pass
        finally:
            rec.save()
            browser.close()
    print(f"{name}: events={len(rec.events)} console={len(rec.console)} failed={len(rec.failed)}")
    data = json.loads((OUT / f"{name}.json").read_text(encoding="utf-8"))
    for event in data["events"]:
        print(f"\n-- {event.get('label')} [{event.get('status')}] {event.get('url')}")
        if event.get("h1"):
            print("   H1:", event["h1"])
        for key in ("note", "extra", "file", "error"):
            if event.get(key):
                print(f"   {key}: {event[key]}")
        if event.get("text"):
            print("   TEXT:", event["text"][:1200].replace("\n", " | "))
    if data["console"]:
        print("   CONSOLE:", json.dumps(data["console"], ensure_ascii=False))
    if data["failed"]:
        print("   HTTP>=400:", json.dumps(data["failed"], ensure_ascii=False))
