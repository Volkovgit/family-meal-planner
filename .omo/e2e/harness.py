"""E2E-помощник для ручного исследования интерфейса (не часть приложения)."""
from __future__ import annotations

import json
import re
import sys
from datetime import date, timedelta
from pathlib import Path

from playwright.sync_api import Page, TimeoutError as PWTimeout, sync_playwright

BASE = "http://127.0.0.1:8000"
OUT = Path(".omo/e2e")
SHOTS = OUT / "shots"
SHOTS.mkdir(parents=True, exist_ok=True)


class Recorder:
    def __init__(self, name: str) -> None:
        self.name = name
        self.events: list[dict] = []
        self.console: list[dict] = []
        self.failed: list[dict] = []
        self.navigations: list[dict] = []

    def attach(self, page: Page) -> None:
        page.on("console", lambda msg: self.console.append({"type": msg.type, "text": msg.text})
                if msg.type in {"error", "warning"} else None)
        page.on("pageerror", lambda exc: self.console.append({"type": "pageerror", "text": str(exc)}))
        page.on("requestfailed", lambda req: self.failed.append(
            {"url": req.url, "failure": req.failure}))
        page.on("response", lambda resp: self._response(resp))

    def _response(self, resp) -> None:  # noqa: ANN001
        if resp.request.resource_type == "document":
            self.navigations.append({"url": resp.url, "status": resp.status,
                                     "method": resp.request.method})
        if resp.status >= 400:
            self.failed.append({"url": resp.url, "status": resp.status,
                                "method": resp.request.method})

    def step(self, label: str, page: Page, note: str = "") -> None:
        try:
            h1 = page.locator("h1").first.inner_text(timeout=3000).strip()
        except Exception:
            h1 = "<нет h1>"
        nav = self.navigations[-1] if self.navigations else {}
        self.events.append({
            "label": label, "url": page.url, "h1": h1, "note": note,
            "get_status": nav.get("status"), "method": nav.get("method"),
            "body": page.locator("body").inner_text()[:6000],
        })

    def screenshot(self, page: Page, label: str) -> None:
        safe = re.sub(r"[^a-z0-9а-я_-]+", "-", label.lower())[:60]
        path = SHOTS / f"{self.name}-{len(self.events):02d}-{safe}.png"
        page.screenshot(path=str(path), full_page=True)

    def save(self) -> None:
        (OUT / f"{self.name}.json").write_text(json.dumps({
            "events": self.events, "console": self.console, "failed": self.failed,
        }, ensure_ascii=False, indent=2), encoding="utf-8")


def fill_family(page: Page, members: list[tuple[str, str]], *, tools_preset: str | None = "С духовкой",
                no_repeat: str = "3", address: str = "") -> None:
    page.goto(f"{BASE}/setup", wait_until="networkidle")
    rows = page.locator(".member-row")
    # Заполняем существующие строки, добиваем нужное количество.
    for index, (label, kcal) in enumerate(members):
        if index > 0 and rows.count() <= index:
            page.click("#add-member")
        row = page.locator(".member-row").nth(index)
        row.locator('[name="member_label"]').fill(label)
        row.locator('[name="member_kcal"]').fill(kcal)
    page.check('[name="restrictions_answer"][value="none"]')
    if tools_preset:
        page.click(f'[data-preset]:has-text("{tools_preset}")')
    else:
        page.check('[name="tools_answer"][value="none"]')
    page.fill('[name="no_repeat_days"]', no_repeat)
    if address:
        page.fill('[name="address"]', address)


def new_week(page: Page, *, week: str | None = None) -> None:
    page.goto(f"{BASE}/", wait_until="networkidle")
    if week:
        page.goto(f"{BASE}/?week={week}", wait_until="networkidle")
    button = page.locator('#new-calculation button[type="submit"]')
    button.click()
    page.wait_for_load_state("networkidle")


def finish_survey(page: Page, *, start: date | None = None, duration: int = 7,
                  skip_desired: bool = True) -> None:
    # Шаг 1
    page.wait_for_selector('form[action^="/survey/"]')
    page.click('button[name="action"][value="next"]')
    page.wait_for_load_state("networkidle")
    # Шаг 2
    page.click(f'button[name="action"][value="{"skip" if skip_desired else "next"}"]')
    page.wait_for_load_state("networkidle")
    # Шаг 3
    if start is not None:
        page.fill('[name="start_date"]', start.isoformat())
    page.select_option('[name="duration_days"]', str(duration))
    page.click('button[name="action"][value="generate"]')
    page.wait_for_load_state("networkidle")


def fresh_start() -> date:
    # Понедельник следующей недели, чтобы не пересекаться с текущей.
    today = date.today()
    return today + timedelta(days=(7 - today.weekday()) % 7 or 7)


def run(fn) -> None:
    name = fn.__name__
    with sync_playwright() as pw:
        browser = pw.chromium.launch()
        context = browser.new_context(viewport={"width": 1280, "height": 900}, locale="ru-RU")
        page = context.new_page()
        rec = Recorder(name)
        rec.attach(page)
        try:
            fn(page, rec)
        except PWTimeout as exc:
            rec.events.append({"label": "TIMEOUT", "url": page.url, "error": str(exc)})
        except Exception as exc:  # noqa: BLE001
            rec.events.append({"label": "ERROR", "url": page.url, "error": repr(exc)})
        finally:
            try:
                rec.screenshot(page, "final")
            except Exception:
                pass
            rec.save()
            browser.close()
    print(f"{name}: events={len(rec.events)} console={len(rec.console)} failed={len(rec.failed)}")


def dump(name: str | None = None) -> None:
    """Печатать записанные события понятным текстом."""
    names = [name] if name else [p.stem for p in sorted(OUT.glob("*.json"))]
    for item in names:
        data = json.loads((OUT / f"{item}.json").read_text(encoding="utf-8"))
        print(f"\n########## {item}")
        for event in data["events"]:
            print(f"\n-- {event.get('label')} [{event.get('get_status')}] {event.get('url')}")
            if event.get("h1"):
                print(f"   H1: {event['h1']}")
            for key in ("group", "after_first", "after_first_text", "after_second",
                        "item", "checked_count", "suggested", "size", "note"):
                if key in event:
                    print(f"   {key}: {event[key]}")
            if event.get("error"):
                print(f"   ERROR: {event['error'][:1500]}")
            if event.get("body"):
                print("   BODY:", event["body"][:2500].replace("\n", " | "))
        if data["console"]:
            print("   CONSOLE:", json.dumps(data["console"], ensure_ascii=False))
        if data["failed"]:
            print("   HTTP>=400:", json.dumps(data["failed"], ensure_ascii=False))


if __name__ == "__main__":
    print("import ok")
