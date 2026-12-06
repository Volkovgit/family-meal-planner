"""Запуск Chromium через Playwright: навигация, тело ответа, детект блокировки.

Один контекст, последовательные навигации, пауза после каждого открытия.
403/429 и страница-капча — SourceBlocked: обход не выполняется (спека §7).
"""
from __future__ import annotations

import hashlib
import time
from dataclasses import dataclass
from typing import Any

BASE_URL = "https://vkusvill.ru"
REQUEST_TIMEOUT_MS = 30_000
_BLOCK_STATUSES = frozenset({403, 429})


class SourceBlocked(RuntimeError):
    """Источник ответил блокировкой — обход остановлен."""


@dataclass(frozen=True)
class FetchedPage:
    html: str
    body: bytes
    status: int

    def hash(self) -> str:
        return hashlib.sha256(self.body).hexdigest()


class BrowserSession:
    """Живой браузер на время прогона: один контекст, один пользовательский агент."""

    def __init__(self, *, headless: bool = True, delay: float = 2.5) -> None:
        from playwright.sync_api import sync_playwright

        self._delay = delay
        self._playwright = sync_playwright().start()
        try:
            self._browser = self._playwright.chromium.launch(headless=headless)
            self._context = self._browser.new_context(
                locale="ru-RU", viewport={"width": 1440, "height": 900},
            )
            self._page = self._context.new_page()
        except Exception:
            self._playwright.stop()
            raise

    def __enter__(self) -> BrowserSession:
        return self

    def __exit__(self, *exc_info: Any) -> None:
        self.close()

    def open(self, url: str) -> FetchedPage:
        response = self._page.goto(url, wait_until="domcontentloaded",
                                   timeout=REQUEST_TIMEOUT_MS)
        try:
            if response is None:
                raise RuntimeError(f"нет ответа для {url}")
            status = response.status
            if status in _BLOCK_STATUSES:
                raise SourceBlocked(f"HTTP {status} для {url}")
            if status >= 400:
                raise RuntimeError(f"HTTP {status} для {url}")
            try:
                body = response.body()
            except Exception:
                body = self._page.content().encode("utf-8")
            html = body.decode("utf-8", errors="replace")
            if _looks_blocked(html):
                raise SourceBlocked(f"страница-капча для {url}")
            return FetchedPage(html=html, body=body, status=status)
        finally:
            if self._delay > 0:
                time.sleep(self._delay)

    def fetch_bytes(self, url: str) -> tuple[bytes, str | None]:
        """Бинарный ресурс (картинка) тем же контекстом: байты и content-type."""
        response = self._page.request.get(url, timeout=REQUEST_TIMEOUT_MS)
        if response.status in _BLOCK_STATUSES:
            raise SourceBlocked(f"HTTP {response.status} для {url}")
        response.raise_for_status()
        if self._delay > 0:
            time.sleep(self._delay)
        return response.body(), response.headers.get("content-type")

    def close(self) -> None:
        try:
            self._context.close()
            self._browser.close()
        finally:
            self._playwright.stop()


def _looks_blocked(html: str) -> bool:
    """Страница-заглушка с капчей и без рецепта в разметке."""
    lowered = html[:400_000].casefold()
    if "application/ld+json" in lowered:
        return False
    return any(marker in lowered for marker in (
        'id="captcha-container"', "smartcaptcha", "доступ ограничен", "are you a robot",
    ))
