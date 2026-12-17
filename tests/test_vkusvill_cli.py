"""CLI сборщика: команды, валидация флагов, офлайн-команды и останов при блокировке."""
from __future__ import annotations

import json
from pathlib import Path

import pytest
from typer.testing import CliRunner

from tools.vkusvill import cli as cli_module
from tools.vkusvill.browser import FetchedPage, SourceUnavailable
from tools.vkusvill.cli import app

SECTION_URL = "https://vkusvill.ru/media/recipes/mnogobelka/"
CARD_ONE = "https://vkusvill.ru/media/recipes/one.html"
CARD_TWO = "https://vkusvill.ru/media/recipes/two.html"
CARD_THREE = "https://vkusvill.ru/media/recipes/three.html"
IMAGE_URL = "https://vkusvill.ru/images/one.jpg"


class _FakeSession:
    """Подмена BrowserSession: отдаёт заранее записанные страницы, сеть не нужна."""

    def __init__(self, browser: _FakeBrowser) -> None:
        self._browser = browser

    def __enter__(self) -> _FakeSession:
        return self

    def __exit__(self, *exc_info: object) -> None:
        return None

    def open(self, url: str) -> FetchedPage:
        self._browser.opened.append(url)
        if url in self._browser.blocked:
            raise SourceUnavailable(f"Page.goto: net::ERR_CONNECTION_TIMED_OUT at {url}")
        remaining = self._browser.flaky.get(url, 0)
        if remaining > 0:
            self._browser.flaky[url] = remaining - 1
            raise SourceUnavailable(f"Page.goto: Timeout 30000ms exceeded. ({url})")
        if url in self._browser.errors:
            raise self._browser.errors[url]
        html = self._browser.pages[url]
        return FetchedPage(html=html, body=html.encode("utf-8"), status=200)

    def fetch_bytes(self, url: str) -> tuple[bytes, str | None]:
        raise AssertionError("в этих тестах картинки качает подмена download_image")


class _FakeBrowser:
    def __init__(
        self,
        pages: dict[str, str],
        *,
        blocked: frozenset[str] = frozenset(),
        errors: dict[str, Exception] | None = None,
        flaky: dict[str, int] | None = None,
    ) -> None:
        self.pages = pages
        self.blocked = blocked
        self.errors = errors or {}
        self.flaky = dict(flaky or {})
        self.opened: list[str] = []

    def __call__(self, *, headless: bool, delay: float) -> _FakeSession:
        return _FakeSession(self)


def _run(tmp_path: Path) -> dict[str, object]:
    payload = json.loads((tmp_path / "index.json").read_text(encoding="utf-8"))
    run: dict[str, object] = payload["run"]
    return run


def _list_page(links: list[str], *, pages: int = 1) -> str:
    anchors = "".join(f'<a class="VM_MediaTizer__Url" href="{href}">{href}</a>' for href in links)
    pager = "".join(f'<a href="?PAGEN_1={number}">{number}</a>' for number in range(1, pages + 1))
    return f"<html><body>{anchors}{pager}</body></html>"


def test_help_lists_commands() -> None:
    result = CliRunner().invoke(app, ["--help"])
    assert result.exit_code == 0
    for name in ("scrape", "reparse", "index"):
        assert name in result.output


def test_index_on_empty_dir_reports_zero(tmp_path: Path) -> None:
    result = CliRunner().invoke(app, ["index", "--out", str(tmp_path)])
    assert result.exit_code == 0
    assert "0" in result.output
    assert (tmp_path / "index.json").is_file()


def test_index_keeps_existing_section_slug(tmp_path: Path) -> None:
    (tmp_path / "recipes").mkdir()
    CliRunner().invoke(app, ["index", "--out", str(tmp_path)])
    result = CliRunner().invoke(app, ["index", "--out", str(tmp_path),
                                      "--section", "https://vkusvill.ru/media/recipes/deserty/"])
    assert result.exit_code == 0
    payload = (tmp_path / "index.json").read_text(encoding="utf-8")
    assert "mnogobelka" in payload


def test_reparse_without_raw_dir_fails_clearly(tmp_path: Path) -> None:
    result = CliRunner().invoke(app, ["reparse", "--out", str(tmp_path)])
    assert result.exit_code == 1
    assert "raw" in result.output.lower()


def test_scrape_rejects_fast_delay(tmp_path: Path) -> None:
    result = CliRunner().invoke(app, ["scrape", "--out", str(tmp_path), "--delay", "0.5"])
    assert result.exit_code == 1
    assert "2" in result.output


def test_scrape_default_delay_is_ten_seconds(tmp_path: Path, monkeypatch) -> None:
    """Дефолтная пауза — 10 с: сайт блокирует частые серии запросов."""
    captured: dict[str, object] = {}

    class FakeSession:
        def __init__(self, **kwargs: object) -> None:
            captured.update(kwargs)

        def __enter__(self) -> FakeSession:
            return self

        def __exit__(self, *exc_info: object) -> None:
            return None

        def open(self, url: str) -> FetchedPage:
            raise SourceUnavailable("тест: сеть не нужна")

    monkeypatch.setattr(cli_module, "BrowserSession", FakeSession)
    CliRunner().invoke(app, ["scrape", "--out", str(tmp_path)])
    assert captured.get("delay") == 10.0


def test_scrape_section_conflict_refused(tmp_path: Path) -> None:
    CliRunner().invoke(app, ["index", "--out", str(tmp_path)])
    result = CliRunner().invoke(app, ["scrape", "--out", str(tmp_path),
                                      "--section", "https://vkusvill.ru/media/recipes/deserty/"])
    assert result.exit_code == 1
    assert "раздел" in result.output


def test_reparse_rewrites_json_from_raw(tmp_path: Path) -> None:
    raw = tmp_path / "raw"
    raw.mkdir()
    (raw / "stir-fray.html").write_text(_minimal_page(), encoding="utf-8")
    result = CliRunner().invoke(app, ["reparse", "--out", str(tmp_path)])
    assert result.exit_code == 0, result.output
    assert (tmp_path / "recipes" / "stir-fray.json").is_file()


def test_scrape_stops_on_blocked_card_with_honest_counters(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    browser = _FakeBrowser(
        pages={SECTION_URL: _list_page([CARD_ONE, CARD_TWO, CARD_THREE]), CARD_ONE: _minimal_page()},
        blocked=frozenset({CARD_TWO}),
    )
    monkeypatch.setattr(cli_module, "BrowserSession", browser)

    result = CliRunner().invoke(app, ["scrape", "--out", str(tmp_path), "--delay", "2"])

    assert result.exit_code == 2
    run = _run(tmp_path)
    assert run["cards_planned"] == 3
    assert run["cards_found"] == 3  # синоним cards_planned для старых читателей
    assert run["cards_fetched"] == 1
    assert run["cards_written"] == 1
    assert run["resumed"] == 0
    assert run["stopped_by"] == "blocked"
    failed = run["failed"]
    assert isinstance(failed, list) and len(failed) == 1
    assert failed[0]["reason"] == "blocked"
    assert "ERR_CONNECTION_TIMED_OUT" in failed[0]["detail"]
    assert CARD_THREE not in browser.opened  # третью карточку не трогали
    assert (tmp_path / "recipes" / "one.json").is_file()


def test_scrape_retries_transient_card_timeout(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Разовый таймаут карточки повторяется, а не обрывает весь прогон."""
    browser = _FakeBrowser(
        pages={SECTION_URL: _list_page([CARD_ONE, CARD_TWO]),
               CARD_ONE: _minimal_page(),
               CARD_TWO: _minimal_page()},
        flaky={CARD_TWO: 2},
    )
    monkeypatch.setattr(cli_module, "BrowserSession", browser)

    result = CliRunner().invoke(app, ["scrape", "--out", str(tmp_path), "--delay", "2"])

    assert result.exit_code == 0, result.output
    run = _run(tmp_path)
    assert run["cards_fetched"] == 2
    assert run["cards_written"] == 2
    assert run["stopped_by"] is None
    assert browser.opened.count(CARD_TWO) == 3


def test_blocked_image_saves_recipe_and_stops(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    browser = _FakeBrowser(pages={
        SECTION_URL: _list_page([CARD_ONE, CARD_TWO]),
        CARD_ONE: _minimal_page(image=IMAGE_URL),
    })

    def blocked_download(session: object, url: str, images_dir: Path, slug: str) -> str | None:
        raise SourceUnavailable("Page.request.get: net::ERR_CONNECTION_RESET")

    monkeypatch.setattr(cli_module, "BrowserSession", browser)
    monkeypatch.setattr(cli_module, "download_image", blocked_download)

    result = CliRunner().invoke(app, ["scrape", "--out", str(tmp_path), "--delay", "2"])

    assert result.exit_code == 2
    run = _run(tmp_path)
    assert run["cards_fetched"] == 1
    assert run["cards_written"] == 1
    assert run["stopped_by"] == "blocked"
    saved = json.loads((tmp_path / "recipes" / "one.json").read_text(encoding="utf-8"))
    assert saved["image"]["local_path"] is None
    assert "image_download_failed" in saved["issues"]
    assert CARD_TWO not in browser.opened


def test_blocked_list_page_stops_before_cards(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    browser = _FakeBrowser(
        pages={SECTION_URL: _list_page([CARD_ONE], pages=2)},
        blocked=frozenset({f"{SECTION_URL}?PAGEN_1=2"}),
    )
    monkeypatch.setattr(cli_module, "BrowserSession", browser)

    result = CliRunner().invoke(app, ["scrape", "--out", str(tmp_path), "--delay", "2"])

    assert result.exit_code == 2
    run = _run(tmp_path)
    assert run["cards_planned"] == 1
    assert run["cards_fetched"] == 0
    assert run["cards_written"] == 0
    assert run["stopped_by"] == "blocked"
    assert CARD_ONE not in browser.opened


def test_failed_reason_keeps_only_first_line(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    boom = RuntimeError("страница не разобралась\nCall log:\n  - waiting for selector\n  - timeout")
    browser = _FakeBrowser(pages={SECTION_URL: _list_page([CARD_ONE])}, errors={CARD_ONE: boom})
    monkeypatch.setattr(cli_module, "BrowserSession", browser)

    result = CliRunner().invoke(app, ["scrape", "--out", str(tmp_path), "--delay", "2"])

    assert result.exit_code == 1
    failed = _run(tmp_path)["failed"]
    assert isinstance(failed, list) and len(failed) == 1
    assert failed[0]["reason"] == "страница не разобралась"


def test_failed_reason_is_truncated(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    browser = _FakeBrowser(
        pages={SECTION_URL: _list_page([CARD_ONE])},
        errors={CARD_ONE: RuntimeError("х" * 500)},
    )
    monkeypatch.setattr(cli_module, "BrowserSession", browser)

    CliRunner().invoke(app, ["scrape", "--out", str(tmp_path), "--delay", "2"])

    failed = _run(tmp_path)["failed"]
    assert isinstance(failed, list) and len(failed) == 1
    assert failed[0]["reason"] == "х" * 300


def test_force_refetches_card_and_image_resume_skips(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    downloads: list[str] = []

    def fake_download(session: object, url: str, images_dir: Path, slug: str) -> str | None:
        downloads.append(url)
        return f"images/{slug}.jpg"

    browser = _FakeBrowser(pages={
        SECTION_URL: _list_page([CARD_ONE]),
        CARD_ONE: _minimal_page(image=IMAGE_URL),
    })
    monkeypatch.setattr(cli_module, "BrowserSession", browser)
    monkeypatch.setattr(cli_module, "download_image", fake_download)
    runner = CliRunner()

    first = runner.invoke(app, ["scrape", "--out", str(tmp_path), "--delay", "2"])
    assert first.exit_code == 0, first.output
    assert (tmp_path / "recipes" / "one.json").is_file()
    assert downloads == [IMAGE_URL]

    browser.opened.clear()
    downloads.clear()
    second = runner.invoke(app, ["scrape", "--out", str(tmp_path), "--delay", "2"])
    assert second.exit_code == 0, second.output
    assert CARD_ONE not in browser.opened  # resume: карточка не перекачивается
    assert downloads == []
    run = _run(tmp_path)
    assert run["resumed"] == 1
    assert run["cards_fetched"] == 0
    assert run["cards_written"] == 0

    browser.opened.clear()
    third = runner.invoke(app, ["scrape", "--out", str(tmp_path), "--delay", "2", "--force"])
    assert third.exit_code == 0, third.output
    assert CARD_ONE in browser.opened  # --force: карточка и картинка заново
    assert downloads == [IMAGE_URL]
    run = _run(tmp_path)
    assert run["resumed"] == 0
    assert run["cards_fetched"] == 1
    assert run["cards_written"] == 1


def _minimal_page(image: str | None = None) -> str:
    recipe: dict[str, object] = {
        "@context": "https://schema.org",
        "@type": "Recipe",
        "name": "Стир-фрай",
        "recipeYield": "4",
        "recipeIngredient": ["Креветки: 600 г"],
        "recipeInstructions": [{"@type": "HowToStep", "text": "Обжарьте."}],
        "nutrition": {"calories": "113.5 ккал"},
    }
    if image is not None:
        recipe["image"] = image
    return (
        "<html><head>"
        f'<script type="application/ld+json">{json.dumps(recipe, ensure_ascii=False)}</script>'
        '</head><body><div data-recipe-id="1"></div></body></html>'
    )
