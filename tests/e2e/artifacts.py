"""Скриншот каждого шага: PNG на диск и изображение в HTML-отчёт pytest."""
from __future__ import annotations

import base64
import re
from pathlib import Path
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from playwright.sync_api import Page


def _slug(value: str) -> str:
    cleaned = re.sub(r"[^0-9A-Za-z_.-]+", "-", value).strip("-")
    return cleaned[:60] or "step"


class Steps:
    """Нумерует шаги теста и прикладывает full-page PNG к отчёту."""

    def __init__(
        self, *, page: Page, extras: object, screenshots_dir: Path, prefix: str,
    ) -> None:
        self._page = page
        self._extras = extras
        self._dir = screenshots_dir
        self._prefix = _slug(prefix)
        self._index = 0

    def shot(self, name: str) -> Path:
        self._page.evaluate(
            "() => document.fonts ? document.fonts.ready.then(() => true) : true"
        )
        png = self._page.screenshot(full_page=True, animations="disabled")
        self._index += 1
        path = self._dir / f"{self._prefix}-{self._index:02d}-{_slug(name)}.png"
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(png)

        from pytest_html import extras as html_extras

        # pytest-html 4 ждёт base64-строку для format_type=image.
        self._extras.append(  # type: ignore[attr-defined]
            html_extras.image(
                base64.b64encode(png).decode("ascii"),
                mime_type="image/png", extension="png", name=path.name,
            )
        )
        return path
