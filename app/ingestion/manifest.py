"""URL-manifest источника рецептов: отобранные вручную карточки, без обхода сайта.

Manifest — небольшой YAML со списком URL и подсказкой приёма пищи.
canonical_url срезает tracking-параметры, чтобы один source_id был одной карточкой.
"""
from __future__ import annotations

from pathlib import Path
from urllib.parse import parse_qsl, urlencode, urlsplit, urlunsplit

import yaml
from pydantic import BaseModel, ConfigDict, Field, field_validator

from app.log import get_logger

log = get_logger(__name__)

_TRACKING_PREFIXES = ("utm_",)
_TRACKING_PARAMS = frozenset(
    {"fbclid", "gclid", "yclid", "ymclid", "ref", "referrer", "source", "_openstat"}
)


class ManifestEntry(BaseModel):
    model_config = ConfigDict(extra="forbid")

    source_id: str = Field(pattern=r"^[A-Za-z0-9][A-Za-z0-9._-]*$")
    url: str
    meal_hint: str | None = None  # zavtrak/obed/uzhin, если отобрано вручную

    @field_validator("url")
    @classmethod
    def _http_url(cls, value: str) -> str:
        parts = urlsplit(value)
        if parts.scheme not in {"https", "http"} or not parts.hostname or parts.username:
            raise ValueError("Источник должен иметь HTTP(S) URL без учётных данных")
        return canonical_url(value)


def canonical_url(url: str) -> str:
    """Убирает utm/tracking-параметры и fragment; остальные параметры сохраняет."""
    parts = urlsplit(url.strip())
    kept = [
        (k, v)
        for k, v in parse_qsl(parts.query, keep_blank_values=True)
        if not k.lower().startswith(_TRACKING_PREFIXES) and k.lower() not in _TRACKING_PARAMS
    ]
    return urlunsplit(
        (parts.scheme, parts.netloc, parts.path, urlencode(sorted(kept)), "")
    )


def source_id_from_url(url: str) -> str:
    """Идентификатор карточки — последний сегмент canonical URL."""
    path = urlsplit(canonical_url(url)).path.rstrip("/")
    slug = path.rsplit("/", 1)[-1]
    if not slug:
        msg = f"cannot derive source_id from url: {url!r}"
        raise ValueError(msg)
    return slug


def load_manifest(path: Path) -> list[ManifestEntry]:
    """Читает YAML-список {source_id?, url, meal_hint?}; source_id выводится из URL."""
    data = yaml.safe_load(Path(path).read_text(encoding="utf-8"))
    if not isinstance(data, list):
        msg = f"manifest must be a YAML list: {path}"
        raise ValueError(msg)
    entries: list[ManifestEntry] = []
    for item in data:
        if not isinstance(item, dict) or "url" not in item:
            msg = f"manifest entry must be a mapping with 'url': {item!r}"
            raise ValueError(msg)
        url = canonical_url(str(item["url"]))
        source_id = str(item.get("source_id") or source_id_from_url(url))
        meal_hint = item.get("meal_hint")
        entries.append(
            ManifestEntry(
                source_id=source_id,
                url=url,
                meal_hint=str(meal_hint) if meal_hint is not None else None,
            )
        )
    log.info("manifest loaded: %s (%d entries)", path, len(entries))
    return entries


def save_manifest(entries: list[ManifestEntry], path: Path) -> None:
    payload = [e.model_dump(mode="json") for e in entries]
    Path(path).write_text(
        yaml.safe_dump(payload, allow_unicode=True, sort_keys=False), encoding="utf-8"
    )
    log.info("manifest saved: %s (%d entries)", path, len(entries))
