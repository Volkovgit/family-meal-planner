"""Импорт рецепта по ссылке из веб-интерфейса (P2-06, спека 11).

Вежливая загрузка одной карточки через `app.ingestion.fetch.fetch_urls`
(один запрос, пауза/ретраи, 403/429/капча — `SourceBlocked`) и разбор
структурированных данных источника. Карточка попадает в каталог со статусом
`needs_review`: утверждение — отдельный шаг в каталоге.

Внутренние адреса (localhost, приватные и служебные IP) запрещены, чтобы
форма не работала как SSRF-прокси; то же проверяется для каждого редиректа.
Живая сеть в тестах запрещена (`forbid_live_http`): транспорт подменяется
через `make_client`.
"""
from __future__ import annotations

import ipaddress
import re
from collections.abc import Callable
from dataclasses import dataclass
from decimal import Decimal, InvalidOperation
from pathlib import Path
from urllib.parse import urlsplit

import httpx
from pydantic import ValidationError
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.db.models import RecipeRow
from app.errors import BadInputError
from app.ingestion.fetch import REQUEST_TIMEOUT_S, USER_AGENT, SourceBlocked, fetch_urls
from app.ingestion.manifest import ManifestEntry, canonical_url, source_id_from_url
from app.ingestion.sources.food_ru import FoodRuParser
from app.ingestion.sources.medlineplus import MedlinePlusParser
from app.log import get_logger
from app.services.contracts import IngredientRaw, Recipe, Unit
from app.services.interfaces import RecipeParser
from app.services.recipes.importer import ResolveIngredient, import_raw_recipe
from app.services.recipes.matching import IngredientIndex
from app.services.recipes.service import CatalogService

log = get_logger(__name__)

MAX_URL_LENGTH = 2048

# Известные источники со своими адаптерами; остальные сайты разбираются
# общим парсером JSON-LD schema.org Recipe (как food.ru).
_KNOWN_SOURCES: dict[str, tuple[str, Callable[[], RecipeParser]]] = {
    "food.ru": ("food_ru", FoodRuParser),
    "www.food.ru": ("food_ru", FoodRuParser),
    "medlineplus.gov": ("medlineplus", MedlinePlusParser),
    "www.medlineplus.gov": ("medlineplus", MedlinePlusParser),
}

_UNITS: dict[str, tuple[Unit, int]] = {
    "g": ("g", 1), "г": ("g", 1), "гр": ("g", 1),
    "грамм": ("g", 1), "грамма": ("g", 1), "граммов": ("g", 1),
    "kg": ("g", 1000), "кг": ("g", 1000),
    "килограмм": ("g", 1000), "килограмма": ("g", 1000), "килограммов": ("g", 1000),
    "ml": ("ml", 1), "мл": ("ml", 1),
    "l": ("ml", 1000), "л": ("ml", 1000),
    "литр": ("ml", 1000), "литра": ("ml", 1000), "литров": ("ml", 1000),
    "pcs": ("pcs", 1), "шт": ("pcs", 1),
    "штука": ("pcs", 1), "штуки": ("pcs", 1), "штук": ("pcs", 1),
}

_BLOCKED_HOST_SUFFIXES = (".localhost", ".local", ".internal", ".home.arpa")

_INTERNAL_ADDRESS_MESSAGE = "Нельзя импортировать рецепты с локальных и внутренних адресов"


@dataclass(frozen=True)
class ImportedRecipe:
    """Результат импорта по ссылке: карточка каталога и признак «уже была»."""

    recipe: Recipe
    existed: bool


def _as_ip(host: str) -> ipaddress.IPv4Address | ipaddress.IPv6Address | None:
    try:
        address = ipaddress.ip_address(host)
    except ValueError:
        return None
    if isinstance(address, ipaddress.IPv6Address) and address.ipv4_mapped is not None:
        return address.ipv4_mapped
    return address


def _check_public_host(url: str) -> None:
    """Запретить localhost, внутренние имена и непубличные IP (защита от SSRF)."""
    try:
        parts = urlsplit(url)
        _ = parts.port
    except ValueError as exc:
        raise BadInputError("Ссылка указана неверно — проверьте адрес") from exc
    if parts.scheme.lower() not in {"http", "https"}:
        raise BadInputError("Поддерживаются только ссылки http:// и https://")
    if not parts.hostname:
        raise BadInputError("В ссылке не указан сайт — проверьте адрес")
    if parts.username or parts.password:
        raise BadInputError("Ссылки с логином или паролем не поддерживаются")
    host = parts.hostname.lower().rstrip(".")
    if host == "localhost" or host.endswith(_BLOCKED_HOST_SUFFIXES):
        raise BadInputError(_INTERNAL_ADDRESS_MESSAGE)
    address = _as_ip(host)
    if address is not None and not address.is_global:
        raise BadInputError(_INTERNAL_ADDRESS_MESSAGE)


def validate_import_url(raw: str) -> str:
    """Проверить ссылку для импорта и вернуть канонический URL без tracking-параметров."""
    value = (raw or "").strip()
    if not value:
        raise BadInputError("Укажите ссылку на рецепт")
    if len(value) > MAX_URL_LENGTH:
        raise BadInputError(
            "Ссылка слишком длинная — укажите адрес карточки рецепта (до 2048 символов)"
        )
    _check_public_host(value)
    return canonical_url(value)


def make_client(transport: httpx.BaseTransport | None = None) -> httpx.Client:
    """HTTP-клиент для загрузки карточки (в тестах подменяется MockTransport)."""

    def guard(request: httpx.Request) -> None:
        # Редирект на внутренний адрес тоже запрещён.
        _check_public_host(str(request.url))

    return httpx.Client(
        headers={"User-Agent": USER_AGENT},
        timeout=REQUEST_TIMEOUT_S,
        follow_redirects=True,
        transport=transport,
        event_hooks={"request": [guard]},
    )


def _source_for(hostname: str) -> tuple[str, RecipeParser]:
    """Источник и адаптер по домену ссылки."""
    host = hostname.lower().rstrip(".")
    known = _KNOWN_SOURCES.get(host)
    if known is not None:
        source, factory = known
        return source, factory()
    base = host.removeprefix("www.")
    source = re.sub(r"[^a-z0-9_-]+", "_", base).strip("_")[:64] or "web"
    return source, FoodRuParser()


def _parse_decimal(text: str | None) -> Decimal | None:
    if not text:
        return None
    try:
        value = Decimal(text.strip().replace(",", "."))
    except InvalidOperation:
        return None
    return value if value.is_finite() and value > 0 else None


def _resolve_ingredient(
    index: IngredientIndex, raw_ing: IngredientRaw,
) -> tuple[int, Unit, Decimal] | None:
    ingredient = index.match([raw_ing.name])
    if ingredient is None:
        return None
    grams = _parse_decimal(raw_ing.grams_equivalent_text)
    if grams is not None:
        return ingredient.id, "g", grams
    quantity = _parse_decimal(raw_ing.quantity_text)
    if quantity is None:
        return None
    key = (raw_ing.unit_text or "").strip().casefold().rstrip(".")
    conversion = _UNITS.get(key)
    if conversion is None:
        raise ValueError(f"неизвестная единица ингредиента {raw_ing.name}: {raw_ing.unit_text!r}")
    unit, factor = conversion
    return ingredient.id, unit, quantity * factor


def _resolver(session: Session) -> ResolveIngredient:
    index = IngredientIndex(CatalogService(session).list_ingredients())

    def resolve(raw_ing: IngredientRaw) -> tuple[int, Unit, Decimal] | None:
        return _resolve_ingredient(index, raw_ing)

    return resolve


def import_recipe_from_url(
    session: Session, url: str, raw_dir: Path, *, client: httpx.Client | None = None,
) -> ImportedRecipe:
    """Скачать карточку по ссылке и сохранить рецепт в каталог как `needs_review`.

    Ошибки сети/блокировки/разбора превращаются в `BadInputError` с понятным
    пользователю текстом; подробности уходят в лог.
    """
    validated = validate_import_url(url)
    parts = urlsplit(validated)
    assert parts.hostname is not None
    source, parser = _source_for(parts.hostname)
    try:
        source_id = source_id_from_url(validated)
        entry = ManifestEntry(source_id=source_id, url=validated)
    except (ValueError, ValidationError) as exc:
        raise BadInputError(
            "В ссылке нет идентификатора рецепта — укажите полный адрес карточки рецепта"
        ) from exc
    own_client = client is None
    if client is None:
        client = make_client()
    try:
        artifacts = fetch_urls([entry], source, Path(raw_dir), pause_s=2.0, client=client)
    except SourceBlocked as exc:
        log.warning("url import: источник заблокирован: %s", exc)
        raise BadInputError(
            "Сайт заблокировал загрузку (HTTP 403/429 или капча). "
            "Попробуйте позже или добавьте рецепт вручную."
        ) from exc
    except httpx.HTTPStatusError as exc:
        log.warning("url import: HTTP ошибка: %s", exc)
        raise BadInputError(
            f"Сайт ответил ошибкой HTTP {exc.response.status_code}. Проверьте ссылку."
        ) from exc
    except httpx.HTTPError as exc:
        log.warning("url import: сеть недоступна: %s", exc)
        raise BadInputError("Не удалось связаться с сайтом. Проверьте подключение и ссылку.") from exc
    finally:
        if own_client:
            client.close()
    if not artifacts:
        raise BadInputError("Не удалось скачать страницу рецепта")
    try:
        raw = parser.parse(artifacts[0])
    except Exception as exc:
        log.warning("url import: ошибка разбора %s: %s", entry.url, exc)
        raise BadInputError("Не удалось разобрать страницу рецепта.") from exc
    if not (raw.title_ru or "").strip():
        raise BadInputError(
            "На странице не найден рецепт: нет структурированных данных schema.org Recipe."
        )
    existed = session.scalars(
        select(RecipeRow.id).where(RecipeRow.source == source, RecipeRow.source_id == source_id),
    ).first() is not None
    catalog = CatalogService(session)
    try:
        recipe = import_raw_recipe(session, raw, _resolver(session))
        if recipe.status == "raw":
            # По ссылке карточка всегда попадает в очередь проверки (P2-06).
            recipe = catalog.update_recipe(recipe.model_copy(update={"status": "needs_review"}))
    except Exception as exc:
        log.warning("url import: ошибка сохранения %s: %s", entry.url, exc)
        raise BadInputError(
            "Не удалось сохранить рецепт в каталог; подробности — в журнале приложения."
        ) from exc
    log.info("url import: %s -> recipe id=%s status=%s", entry.url, recipe.id, recipe.status)
    return ImportedRecipe(recipe=recipe, existed=existed)


def own_recipes(session: Session) -> list[Recipe]:
    """«Мои рецепты»: не демонстрационные карточки каталога, новые сверху (P2-06)."""
    recipes = [
        recipe for recipe in CatalogService(session).list_recipes()
        if not recipe.is_demo and recipe.status != "hidden"
    ]
    return sorted(recipes, key=lambda recipe: recipe.id, reverse=True)
