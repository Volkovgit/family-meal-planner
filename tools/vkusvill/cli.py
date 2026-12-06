"""CLI сборщика: scrape / reparse / index (спека §7).

Браузер запускается только в scrape; index и reparse работают офлайн.
"""
from __future__ import annotations

import hashlib
import json
from datetime import UTC, datetime
from pathlib import Path
from typing import Annotated, Any

import typer

from tools.vkusvill.models import SectionRef
from tools.vkusvill.parse import card_links, parse_pager_max, parse_recipe
from tools.vkusvill.storage import (
    assert_same_section,
    has_recipe,
    load_index,
    rebuild_index,
    save_recipe,
)

DEFAULT_SECTION = "https://vkusvill.ru/media/recipes/mnogobelka/"
DEFAULT_OUT = Path("data/vkusvill")
MIN_DELAY_S = 2.0

app = typer.Typer(no_args_is_help=True,
                  help="Сборщик рецептов ВкусВилл: браузер → JSON.")


def _section_ref(url: str) -> SectionRef:
    normalized = url if url.endswith("/") else f"{url}/"
    slug = normalized.rstrip("/").rsplit("/", 1)[-1] or "section"
    return SectionRef(slug=slug, title=None, url=normalized)


def _stored_section(out: Path, fallback: SectionRef) -> SectionRef:
    """Раздел из существующего index.json: команда index его не переписывает."""
    index = load_index(out) or {}
    saved = index.get("section")
    if isinstance(saved, dict) and saved.get("slug"):
        return SectionRef(slug=str(saved["slug"]), title=saved.get("title"),
                          url=str(saved.get("url") or fallback.url))
    return fallback


def _slug_from_url(url: str) -> str:
    return url.rsplit("/", 1)[-1].removesuffix(".html")


@app.command()
def index(out: Annotated[Path, typer.Option("--out", help="Каталог данных")] = DEFAULT_OUT,
          section: Annotated[str, typer.Option("--section")] = DEFAULT_SECTION) -> None:
    """Пересобрать index.json из собранных файлов (без сети)."""
    ref = _stored_section(out, _section_ref(section))
    payload = rebuild_index(out, ref, {})
    typer.echo(json.dumps({"recipes_written": payload["recipes_written"],
                           "index": str(out / "index.json")}, ensure_ascii=False))


@app.command()
def reparse(out: Annotated[Path, typer.Option("--out")] = DEFAULT_OUT,
            section: Annotated[str, typer.Option("--section")] = DEFAULT_SECTION) -> None:
    """Пересобрать JSON рецептов из raw/<slug>.html (нужен scrape --keep-html)."""
    raw_dir = out / "raw"
    if not raw_dir.is_dir():
        typer.secho(
            "Нет каталога raw: reparse работает только после scrape --keep-html",
            fg=typer.colors.RED,
        )
        raise typer.Exit(code=1)
    base = _stored_section(out, _section_ref(section))
    parsed = 0
    failures: list[str] = []
    for path in sorted(raw_dir.glob("*.html")):
        html = path.read_text(encoding="utf-8", errors="replace")
        url = f"{base.url}{path.stem}.html"
        try:
            recipe = parse_recipe(html, url=url, section=base,
                                  fetched_at=datetime.now(UTC),
                                  content_hash=f"sha256:{hashlib.sha256(html.encode()).hexdigest()}")
        except Exception as exc:
            failures.append(f"{path.name}: {exc}")
            continue
        if recipe is None:
            failures.append(f"{path.name}: нет JSON-LD Recipe")
            continue
        save_recipe(out, recipe)
        parsed += 1
    rebuild_index(out, base, {})
    typer.echo(f"Разобрано: {parsed}, ошибок: {len(failures)}")
    for failure in failures:
        typer.secho(f"  {failure}", fg=typer.colors.YELLOW)
    if failures:
        raise typer.Exit(code=1)


@app.command()
def scrape(
    out: Annotated[Path, typer.Option("--out")] = DEFAULT_OUT,
    section: Annotated[str, typer.Option("--section")] = DEFAULT_SECTION,
    delay: Annotated[float, typer.Option("--delay")] = 2.5,
    max_pages: Annotated[int | None, typer.Option("--max-pages")] = None,
    limit: Annotated[int | None, typer.Option("--limit")] = None,
    show: Annotated[bool, typer.Option("--show", help="Показать окно браузера")] = False,
    no_images: Annotated[bool, typer.Option("--no-images")] = False,
    keep_html: Annotated[bool, typer.Option("--keep-html")] = False,
    force: Annotated[bool, typer.Option("--force", help="Игнорировать resume")] = False,
    retries: Annotated[int, typer.Option("--retries")] = 3,
) -> None:
    """Собрать раздел браузером: список → карточки → JSON и картинки."""
    if delay < MIN_DELAY_S:
        typer.secho(f"Пауза не меньше {MIN_DELAY_S:g} с (Crawl-delay в robots.txt)",
                    fg=typer.colors.RED)
        raise typer.Exit(code=1)
    ref = _section_ref(section)
    try:
        assert_same_section(out, ref)
    except ValueError as exc:
        typer.secho(str(exc), fg=typer.colors.RED)
        raise typer.Exit(code=1) from exc

    from tools.vkusvill.browser import BrowserSession, SourceBlocked
    from tools.vkusvill.images import download_image

    started_at = datetime.now(UTC).isoformat()
    skipped: list[dict[str, Any]] = []
    failed: list[dict[str, Any]] = []
    written = 0
    resumed = 0

    with BrowserSession(headless=not show, delay=delay) as session:
        first = session.open(ref.url)
        pager_max = parse_pager_max(first.html)
        last_page = min(pager_max, max_pages) if max_pages else pager_max
        links: list[str] = []
        for page_number in range(1, last_page + 1):
            html = first.html if page_number == 1 else session.open(
                f"{ref.url}?PAGEN_1={page_number}"
            ).html
            page_links = card_links(html)
            new_links = [link for link in page_links if link not in links]
            if not new_links:
                typer.secho(f"страница {page_number}: новых карточек нет, остановка",
                            fg=typer.colors.YELLOW)
                break
            links.extend(new_links)
            if limit is not None and len(links) >= limit:
                break
        cards_found = len(links[:limit] if limit is not None else links)
        targets = links[:limit] if limit is not None else links

        for url in targets:
            slug = _slug_from_url(url)
            if not force and has_recipe(out, slug):
                resumed += 1
                continue
            try:
                page = None
                for attempt in range(1, retries + 1):
                    try:
                        page = session.open(url)
                        break
                    except SourceBlocked:
                        raise
                    except Exception as exc:
                        if attempt == retries:
                            raise
                        typer.secho(f"повтор {attempt}/{retries}: {exc}",
                                    fg=typer.colors.YELLOW)
                assert page is not None
                if keep_html:
                    raw_dir = out / "raw"
                    raw_dir.mkdir(parents=True, exist_ok=True)
                    (raw_dir / f"{slug}.html").write_text(page.html, encoding="utf-8")
                recipe = parse_recipe(
                    page.html, url=url, section=ref, fetched_at=datetime.now(UTC),
                    content_hash=f"sha256:{hashlib.sha256(page.body).hexdigest()}",
                )
            except SourceBlocked as exc:
                typer.secho(f"Источник заблокирован: {exc}", fg=typer.colors.RED)
                failed.append({"url": url, "reason": "blocked"})
                raise typer.Exit(code=2) from exc
            except Exception as exc:
                failed.append({"url": url, "reason": str(exc)})
                continue
            if recipe is None:
                skipped.append({"url": url, "reason": "not_a_recipe"})
                continue
            if not no_images and recipe.image is not None and recipe.image.source_url:
                relative = download_image(session, recipe.image.source_url, out / "images", slug)
                if relative is None:
                    recipe.issues.append("image_download_failed")
                else:
                    recipe.image.local_path = relative
            save_recipe(out, recipe)
            written += 1
            typer.echo(f"[{written + resumed}/{cards_found}] {recipe.title}")

    payload = rebuild_index(out, ref, {
        "mode": "partial" if limit is not None or max_pages is not None else "full",
        "started_at": started_at,
        "cards_found": cards_found,
        "skipped": skipped,
        "failed": failed,
    })
    typer.echo(
        f"Готово: записано {written}, resume {resumed}, карточек {cards_found}, "
        f"ошибок {len(failed)}, всего в index {payload['recipes_written']}"
    )
    if failed:
        raise typer.Exit(code=1)
