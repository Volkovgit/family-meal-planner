"""Запуск Chromium через Playwright: навигация, тело ответа, детект блокировки.

Один контекст, последовательные навигации, пауза после каждого открытия.
403/429 и страница-капча — SourceBlocked: обход не выполняется (спека §7).
Сетевой обрыв или таймаут — SourceUnavailable (наследник SourceBlocked): сайт
не отвечает, долбить его следующими карточками бессмысленно.
"""
from __future__ import annotations

import hashlib
import time
from dataclasses import dataclass
from typing import Any

BASE_URL = "https://vkusvill.ru"
REQUEST_TIMEOUT_MS = 30_000
_BLOCK_STATUSES = frozenset({403, 429})

# Признаки «сайт недоступен» в тексте исключения Playwright/HTTP-клиента.
# «timeout» ловит и `Page.goto: Timeout 30000ms exceeded.`, и net::ERR_*.
_NETWORK_MARKERS = (
    "err_connection_timed_out",
    "err_connection_reset",
    "err_connection_closed",
    "err_connection_refused",
    "err_name_not_resolved",
    "err_timed_out",
    "err_internet_disconnected",
    "err_address_unreachable",
    "err_network_changed",
    "timeout",
    "timed out",
)


class SourceBlocked(RuntimeError):
    """Источник ответил блокировкой — обход остановлен."""


class SourceUnavailable(SourceBlocked):
    """Источник не отвечает (таймаут/обрыв сети) — обход остановлен."""


@dataclass(frozen=True)
class FetchedPage:
    html: str
    body: bytes
    status: int

    def hash(self) -> str:
        return hashlib.sha256(self.body).hexdigest()


def _first_line(exc: BaseException) -> str:
    """Первая строка сообщения без многострочного Playwright call log."""
    text = str(exc).strip()
    if not text:
        return exc.__class__.__name__
    return text.splitlines()[0][:300].strip()


def _is_network_failure(exc: BaseException) -> bool:
    """Сетевой таймаут или обрыв, а не ответ сайта (403, 404, капча)."""
    if isinstance(exc, TimeoutError):
        return True
    text = str(exc).casefold()
    return any(marker in text for marker in _NETWORK_MARKERS)


def _unavailable(url: str, exc: BaseException) -> SourceUnavailable:
    return SourceUnavailable(f"сеть недоступна: {_first_line(exc)} ({url})")


class BrowserSession:
    """Живой браузер на время прогона: один контекст, один пользовательский агент."""

    def __init__(self, *, headless: bool = True, delay: float = 10.0) -> None:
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
        try:
            response = self._page.goto(url, wait_until="domcontentloaded",
                                       timeout=REQUEST_TIMEOUT_MS)
        except Exception as exc:
            if _is_network_failure(exc):
                raise _unavailable(url, exc) from exc
            raise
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
        try:
            response = self._page.request.get(url, timeout=REQUEST_TIMEOUT_MS)
        except Exception as exc:
            if _is_network_failure(exc):
                raise _unavailable(url, exc) from exc
            raise
        if response.status in _BLOCK_STATUSES:
            raise SourceBlocked(f"HTTP {response.status} для {url}")
        if response.status >= 400:
            raise RuntimeError(f"HTTP {response.status} для {url}")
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
