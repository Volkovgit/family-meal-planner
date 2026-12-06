"""Вежливая загрузка страниц источника в локальные артефакты.

Один запрос одновременно, пауза >= pause_s между запросами, timeout 15 с,
до 3 попыток на сетевые ошибки. 403/429/капча — SourceBlocked: источник
останавливается, обхода нет. Resume: готовый артефакт с meta не перекачивается.
"""
from __future__ import annotations

import hashlib
import re
import time
from datetime import UTC, datetime
from pathlib import Path

import httpx

from app.ingestion.manifest import ManifestEntry, load_manifest, save_manifest
from app.log import get_logger
from app.services.contracts import SourceArtifact

log = get_logger(__name__)

USER_AGENT = "family-meal-planner/1.0 (+https://github.com/family-meal-planner; recipe ingestion)"
REQUEST_TIMEOUT_S = 15.0
MAX_ATTEMPTS = 3

_CAPTCHA_MARKERS = ("are you a robot", "доступ ограничен")
_BLOCK_STATUSES = frozenset({403, 429})


class SourceBlocked(RuntimeError):
    """Источник ответил блокировкой (403/429/капча) — обход остановлен."""


def _artifact_paths(raw_dir: Path, source: str, source_id: str) -> tuple[Path, Path]:
    base = raw_dir / source
    return base / f"{source_id}.html", base / f"{source_id}.meta.json"


def _load_meta(meta_path: Path) -> SourceArtifact:
    return SourceArtifact.model_validate_json(meta_path.read_text(encoding="utf-8"))


def _looks_blocked(body: bytes) -> bool:
    text = body[:200_000].decode("utf-8", errors="ignore").lower()
    title = re.search(r"<title[^>]*>(.*?)</title>", text, re.S)
    if title and any(word in title[1] for word in ("captcha", "робот", "just a moment")):
        return True
    return any(marker in text for marker in _CAPTCHA_MARKERS) or (
        ("smartcaptcha" in text or "captcha" in text) and "application/ld+json" not in text
    )


def _fetch_one(
    client: httpx.Client, url: str, pause_s: float
) -> httpx.Response:
    last_exc: httpx.TransportError | None = None
    deadline = time.monotonic() + REQUEST_TIMEOUT_S * MAX_ATTEMPTS
    for attempt in range(1, MAX_ATTEMPTS + 1):
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            break
        if attempt > 1:
            time.sleep(min(pause_s, remaining))
        try:
            response = client.get(url, timeout=min(REQUEST_TIMEOUT_S, remaining))
        except httpx.TransportError as exc:
            last_exc = exc
            log.warning("fetch attempt %d/%d failed for %s: %s", attempt, MAX_ATTEMPTS, url, exc)
            continue
        if response.status_code in _BLOCK_STATUSES:
            msg = f"source blocked: HTTP {response.status_code} for {url}"
            raise SourceBlocked(msg)
        if response.status_code == 200 and _looks_blocked(response.content):
            msg = f"source blocked: captcha marker in body for {url}"
            raise SourceBlocked(msg)
        if response.status_code >= 500 and attempt < MAX_ATTEMPTS:
            log.warning("fetch attempt %d/%d: HTTP %d for %s",
                        attempt, MAX_ATTEMPTS, response.status_code, url)
            continue
        response.raise_for_status()
        return response
    msg = f"fetch failed after {MAX_ATTEMPTS} attempts for {url}: {last_exc}"
    raise SourceBlocked(msg) from last_exc


def fetch_urls(
    manifest: list[ManifestEntry],
    source: str,
    raw_dir: Path,
    pause_s: float = 2.0,
    *,
    force: bool = False,
    client: httpx.Client | None = None,
) -> list[SourceArtifact]:
    """Скачивает карточки manifest в data/raw/<source>/, возвращает артефакты.

    Resume: существующая пара html+meta возвращается без запроса (unless force).
    """
    raw_dir = Path(raw_dir)
    if not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_-]*", source):
        raise ValueError("Некорректное имя источника")
    pause_s = max(2.0, pause_s)
    (raw_dir / source).mkdir(parents=True, exist_ok=True)
    manifest_path = raw_dir / source / "manifest.yaml"
    saved_entries = load_manifest(manifest_path) if manifest_path.exists() else []
    by_id = {entry.source_id: entry for entry in saved_entries}
    by_id.update({entry.source_id: entry for entry in manifest})
    save_manifest(list(by_id.values()), manifest_path)
    own_client = client is None
    if client is None:
        client = httpx.Client(
            headers={"User-Agent": USER_AGENT},
            timeout=REQUEST_TIMEOUT_S,
            follow_redirects=True,
        )
    artifacts: list[SourceArtifact] = []
    made_request = False
    try:
        for entry in manifest:
            html_path, meta_path = _artifact_paths(raw_dir, source, entry.source_id)
            if not force and html_path.exists() and meta_path.exists():
                artifact = _load_meta(meta_path)
                artifacts.append(artifact)
                log.info("resume: %s already fetched, skipping", entry.source_id)
                continue
            if made_request and pause_s > 0:
                time.sleep(pause_s)
            response = _fetch_one(client, entry.url, pause_s)
            made_request = True
            body = response.content
            html_path.write_bytes(body)
            artifact = SourceArtifact(
                source=source,
                source_id=entry.source_id,
                url=entry.url,
                fetched_at=datetime.now(UTC),
                content_hash=hashlib.sha256(body).hexdigest(),
                parser_version="0",  # обновляется при parse
                content_type=response.headers.get("content-type"),
                http_status=response.status_code,
                local_path=str(html_path),
            )
            meta_path.write_text(artifact.model_dump_json(), encoding="utf-8")
            artifacts.append(artifact)
            log.info(
                "fetched %s: HTTP %d, %d bytes -> %s",
                entry.url, response.status_code, len(body), html_path,
            )
    finally:
        if own_client:
            client.close()
    return artifacts
