"""Общие помощники приёмки: Recorder, BASE, навигация, скриншоты."""
from __future__ import annotations

import json
import re
from pathlib import Path

from playwright.sync_api import Page, TimeoutError as PWTimeout, sync_playwright

BASE = "http://127.0.0.1:8013"
OUT = Path(".omo/e2e")
SHOTS = OUT / "shots-accept"
SHOTS.mkdir(parents=True, exist_ok=True)
RESULTS = OUT / "acc"


class Recorder:
    def __init__(self, name: str) -> None:
        self.name = name
        self.events: list[dict] = []
        self.console: list[dict] = []
        self.failed: list[dict] = []
        self.navigations: list[dict] = []
        self.checks: dict[str, dict] = {}

    def attach(self, page: Page) -> None:
        def on_console(msg) -> None:  # noqa: ANN001
            if msg.type in ("error", "warning"):
                self.console.append({"type": msg.type, "text": msg.text})

        def on_pageerror(exc) -> None:  # noqa: ANN001
            self.console.append({"type": "pageerror", "text": str(exc)})

        def on_failed(req) -> None:  # noqa: ANN001
            self.failed.append({"url": req.url, "failure": str(req.failure)})

        page.on("console", on_console)
        page.on("pageerror", on_pageerror)
        page.on("requestfailed", on_failed)
        page.on("response", self._response)

    def _response(self, resp) -> None:  # noqa: ANN001
        if resp.request.resource_type == "document":
            self.navigations.append({"url": resp.url, "status": resp.status,
                                     "method": resp.request.method})
        if resp.status >= 400:
            self.failed.append({"url": resp.url, "status": resp.status,
                                "method": resp.request.method})

    def step(self, label: str, page: Page, note: str = "", body_limit: int = 4000) -> None:
        try:
            h1 = page.locator("h1").first.inner_text(timeout=3000).strip()
        except Exception:
            h1 = "<нет h1>"
        nav = self.navigations[-1] if self.navigations else {}
        self.events.append({
            "label": label, "url": page.url, "h1": h1, "note": note,
            "status": nav.get("status"), "method": nav.get("method"),
            "body": page.locator("body").inner_text()[:body_limit],
        })

    def shot(self, page: Page, label: str) -> str:
        safe = re.sub(r"[^0-9a-zA-Zа-яА-Я_-]+", "-", label.lower())[:60]
        path = SHOTS / f"{self.name}-{len(self.events):02d}-{safe}.png"
        page.screenshot(path=str(path), full_page=True)
        return str(path)

    def check(self, key: str, ok: bool, detail: str, extra: dict | None = None) -> None:
        self.checks[key] = {"ok": bool(ok), "detail": detail, **(extra or {})}

    def save(self) -> None:
        RESULTS.mkdir(parents=True, exist_ok=True)
        (RESULTS / f"{self.name}.json").write_text(json.dumps({
            "events": self.events, "console": self.console, "failed": self.failed,
            "checks": self.checks,
        }, ensure_ascii=False, indent=2), encoding="utf-8")


def run(fn) -> None:
    name = fn.__name__
    with sync_playwright() as pw:
        browser = pw.chromium.launch()
        context = browser.new_context(viewport={"width": 1280, "height": 1000}, locale="ru-RU")
        page = context.new_page()
        page.set_default_timeout(120000)
        rec = Recorder(name)
        rec.attach(page)
        try:
            fn(page, rec)
        except PWTimeout as exc:
            rec.events.append({"label": "TIMEOUT", "url": page.url, "error": str(exc)[:2000]})
        except Exception as exc:  # noqa: BLE001
            rec.events.append({"label": "ERROR", "url": page.url, "error": repr(exc)[:2000]})
        finally:
            try:
                rec.shot(page, "final")
            except Exception:
                pass
            rec.save()
            browser.close()
    data = json.loads((RESULTS / f"{name}.json").read_text(encoding="utf-8"))
    print(f"\n=== {name}: events={len(data['events'])} console={len(data['console'])} "
          f"failed={len(data['failed'])}")
    for key, value in data["checks"].items():
        verdict = "OK" if value["ok"] else "ДЕФЕКТ"
        print(f"  [{verdict}] {key}: {value['detail']}")
    for event in data["events"]:
        print(f"  -- {event.get('label')} [{event.get('status')}] {event.get('url')}")
        if event.get("h1"):
            print(f"     H1: {event['h1']}")
        if event.get("note"):
            print(f"     note: {event['note']}")
        if event.get("error"):
            print(f"     ERROR: {event['error'][:800]}")
    if data["console"]:
        print("  CONSOLE:", json.dumps(data["console"], ensure_ascii=False)[:2000])
    if data["failed"]:
        print("  HTTP>=400:", json.dumps(data["failed"], ensure_ascii=False)[:2000])
