"""Распознавание сетевых сбоев браузера: только строки исключений, без сети."""
from __future__ import annotations

import pytest

from tools.vkusvill.browser import (
    BrowserSession,
    SourceBlocked,
    SourceUnavailable,
    _is_network_failure,
)


class _FakeResponse:
    def __init__(self, status: int, body: bytes = b"", content_type: str | None = None) -> None:
        self.status = status
        self._body = body
        self.headers = {"content-type": content_type} if content_type else {}

    def body(self) -> bytes:
        return self._body

    def raise_for_status(self) -> None:  # правая рука Playwright; код её не вызывает
        raise AssertionError("raise_for_status не должен использоваться")


class _FakePage:
    def __init__(
        self, *, goto: Exception | None = None, response: _FakeResponse | None = None,
        request_get: Exception | None = None,
    ) -> None:
        self._goto = goto
        self._response = response
        self._request_get = request_get
        self.request = self

    def goto(self, url: str, *, wait_until: str | None = None,
             timeout: int | None = None) -> _FakeResponse | None:
        if self._goto is not None:
            raise self._goto
        return self._response

    def get(self, url: str, *, timeout: int | None = None) -> _FakeResponse:
        if self._request_get is not None:
            raise self._request_get
        assert self._response is not None
        return self._response

    def content(self) -> str:
        return "<html></html>"


def _session(page: _FakePage) -> BrowserSession:
    session = BrowserSession.__new__(BrowserSession)
    session._page = page  # type: ignore[attr-defined]
    session._delay = 0.0  # type: ignore[attr-defined]
    return session


@pytest.mark.parametrize("text", [
    "Page.goto: net::ERR_CONNECTION_TIMED_OUT at https://vkusvill.ru/media/recipes/x.html",
    "Page.goto: net::ERR_CONNECTION_RESET at https://vkusvill.ru/",
    "Page.goto: net::ERR_CONNECTION_CLOSED at https://vkusvill.ru/",
    "Page.goto: net::ERR_NAME_NOT_RESOLVED at https://vkusvill.ru/",
    "Page.goto: net::ERR_TIMED_OUT at https://vkusvill.ru/",
    "Page.goto: Timeout 30000ms exceeded.",
])
def test_network_failure_is_recognized(text: str) -> None:
    assert _is_network_failure(RuntimeError(text))


def test_builtin_timeout_error_is_recognized() -> None:
    assert _is_network_failure(TimeoutError("timed out"))


@pytest.mark.parametrize("text", [
    "HTTP 404 для https://vkusvill.ru/media/recipes/x.html",
    "нет ответа для https://vkusvill.ru/",
    "страница-капча для https://vkusvill.ru/",
])
def test_http_errors_are_not_network_failures(text: str) -> None:
    assert not _is_network_failure(RuntimeError(text))


def test_goto_timeout_raises_source_unavailable() -> None:
    page = _FakePage(goto=RuntimeError(
        "Page.goto: net::ERR_CONNECTION_TIMED_OUT at https://vkusvill.ru/\nCall log: ..."
    ))
    with pytest.raises(SourceUnavailable, match="ERR_CONNECTION_TIMED_OUT"):
        _session(page).open("https://vkusvill.ru/")


def test_source_unavailable_is_source_blocked() -> None:
    assert issubclass(SourceUnavailable, SourceBlocked)


def test_goto_generic_error_is_not_converted() -> None:
    page = _FakePage(goto=RuntimeError("селектор не найден"))
    with pytest.raises(RuntimeError, match="селектор"):
        _session(page).open("https://vkusvill.ru/")


def test_fetch_bytes_timeout_raises_source_unavailable() -> None:
    page = _FakePage(request_get=RuntimeError("net::ERR_CONNECTION_RESET"))
    with pytest.raises(SourceUnavailable, match="ERR_CONNECTION_RESET"):
        _session(page).fetch_bytes("https://vkusvill.ru/img/x.jpg")


def test_fetch_bytes_status_error_is_plain_runtime_error() -> None:
    page = _FakePage(response=_FakeResponse(404))
    with pytest.raises(RuntimeError, match="HTTP 404"):
        _session(page).fetch_bytes("https://vkusvill.ru/img/x.jpg")


def test_fetch_bytes_returns_body_and_content_type() -> None:
    page = _FakePage(response=_FakeResponse(200, b"\xff\xd8\xff-data", "image/jpeg"))
    body, content_type = _session(page).fetch_bytes("https://vkusvill.ru/img/x.jpg")
    assert body == b"\xff\xd8\xff-data"
    assert content_type == "image/jpeg"


def test_open_block_status_is_source_blocked() -> None:
    page = _FakePage(response=_FakeResponse(403))
    with pytest.raises(SourceBlocked, match="HTTP 403"):
        _session(page).open("https://vkusvill.ru/")
