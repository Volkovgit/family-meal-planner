"""Скачивание картинок: сетевой обрыв — SourceBlocked, остальное — не фатально."""
from __future__ import annotations

from pathlib import Path

import pytest

from tools.vkusvill.browser import SourceBlocked, SourceUnavailable
from tools.vkusvill.images import download_image


class _Session:
    def __init__(self, *, body: bytes = b"", error: Exception | None = None) -> None:
        self._body = body
        self._error = error

    def fetch_bytes(self, url: str) -> tuple[bytes, str | None]:
        if self._error is not None:
            raise self._error
        return self._body, "image/jpeg"


def test_network_failure_propagates_as_source_blocked(tmp_path: Path) -> None:
    session = _Session(error=SourceUnavailable("Page.request.get: net::ERR_CONNECTION_RESET"))
    with pytest.raises(SourceBlocked, match="ERR_CONNECTION_RESET"):
        download_image(session, "https://vkusvill.ru/x.jpg", tmp_path / "images", "x")  # type: ignore[arg-type]


def test_raw_playwright_timeout_is_converted_to_source_blocked(tmp_path: Path) -> None:
    session = _Session(error=RuntimeError("Page.request.get: net::ERR_CONNECTION_TIMED_OUT"))
    with pytest.raises(SourceBlocked) as raised:
        download_image(session, "https://vkusvill.ru/x.jpg", tmp_path / "images", "x")  # type: ignore[arg-type]
    assert "ERR_CONNECTION_TIMED_OUT" in str(raised.value)


def test_http_error_returns_none_and_writes_nothing(tmp_path: Path) -> None:
    session = _Session(error=RuntimeError("HTTP 404 для https://vkusvill.ru/x.jpg"))
    assert download_image(session, "https://vkusvill.ru/x.jpg", tmp_path / "images", "x") is None  # type: ignore[arg-type]
    assert not (tmp_path / "images").exists()


def test_empty_body_returns_none(tmp_path: Path) -> None:
    session = _Session(body=b"")
    assert download_image(session, "https://vkusvill.ru/x.jpg", tmp_path / "images", "x") is None  # type: ignore[arg-type]


def test_success_writes_file_and_returns_relative_path(tmp_path: Path) -> None:
    session = _Session(body=b"\xff\xd8\xffjpeg-data")
    relative = download_image(session, "https://vkusvill.ru/x.jpg", tmp_path / "images", "x")  # type: ignore[arg-type]
    assert relative == "images/x.jpg"
    assert (tmp_path / "images" / "x.jpg").is_file()
