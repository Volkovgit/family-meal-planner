"""Разбор страниц ВкусВилл: карточка рецепта, пейджер, ссылки списка (спека §8).

Основа — JSON-LD schema.org/Recipe, уточнение — HTML (ингредиенты с
data-base-quantity, блок пищевой ценности, теги, коллекции). Неизвестное —
None плюс issue; ничего не выдумывается. Модуль не ходит в сеть.
"""
from __future__ import annotations

import json
import re
from datetime import datetime
from decimal import Decimal, InvalidOperation
from html import unescape
from typing import Any

from tools.vkusvill.models import (
    IngredientLine,
    Nutrition,
    NutritionSourceText,
    Rating,
    RecipeImageRef,
    RecipeTags,
    ScrapedRecipe,
    SectionRef,
    Servings,
    Step,
    TagRef,
    Timing,
)

BASE_URL = "https://vkusvill.ru"
RECIPES_MARKER = "/media/recipes/"

_JSONLD_RE = re.compile(
    r'<script[^>]*type=["\']application/ld\+json["\'][^>]*>(.*?)</script>',
    re.DOTALL | re.IGNORECASE,
)
_BR_RE = re.compile(r"<br\s*/?>", re.IGNORECASE)
_TAG_RE = re.compile(r"<[^>]+>")
_PAGER_RE = re.compile(r"PAGEN_1=(\d+)")

_INGREDIENT_ITEM_RE = re.compile(
    r'js-media-ingredients-list__item[^>]*>(.*?)(?=js-media-ingredients-list__item|'
    r"VM_RecipeRightBlock__More|<div class=\"VM_RecipeRightBlock\"|$)",
    re.DOTALL,
)
_INGREDIENT_NAME_RE = re.compile(
    r'VM_RecipeRightBlock__ItemName[^>]*>(.*?)</div>', re.DOTALL
)
_BASE_QUANTITY_RE = re.compile(r'data-base-quantity="([^"]*)"')
_BASE_PORTIONS_RE = re.compile(r'data-base-portions="(\d+)"')
_QUANTITY_UNIT_RE = re.compile(r'js-vm-recipe-quantity-text[^>]*>(.*?)</div>', re.DOTALL)
_HTML_NUTRITION_RE = re.compile(
    r"Пищевая ценность на&nbsp;100\s*г", re.IGNORECASE
)
_NUTRITION_ITEM_RE = re.compile(
    r'VM_RecipeRightBlock__ItemName[^>]*>\s*(Калории|Белки|Жиры|Углеводы|'
    r"Клетчатка)\s*</div>\s*<div class=\"VM_RecipeRightBlock__ItemValue\"[^>]*>\s*"
    r"([^<]*)</div>",
    re.DOTALL,
)
_COLLECTION_RE = re.compile(
    r'<a href="([^"]*)" class="VM_RecipeLinks__Item[^"]*"[^>]*>\s*([^<]*?)\s*</a>',
    re.DOTALL,
)
_SITE_TAG_RE = re.compile(
    r'<a href="([^"]*)" class="[^"]*js-vm-detail-tag-btn[^"]*"[^>]*>'
    r'.*?class="VM_ChipsItem__Text"[^>]*>\s*([^<]*?)\s*</div>',
    re.DOTALL,
)
_CARD_LINK_RE = re.compile(
    r'<a\b[^>]*\bclass="[^"]*VM_MediaTizer__Url[^"]*"[^>]*\bhref="([^"]+)"',
)
_CARD_LINK_ALT_RE = re.compile(
    r'<a\b[^>]*\bhref="([^"]+)"[^>]*\bclass="[^"]*VM_MediaTizer__Url[^"]*"',
)
_RECIPE_ID_RE = re.compile(r'data-recipe-id="(\d+)"')
_SLUG_RE = re.compile(r"/([a-z0-9_-]+)\.html$")

_NUMBER_RE = re.compile(r"\d+(?:[.,]\d+)?")
_RANGE_RE = re.compile(r"^\s*(\d+(?:[.,]\d+)?)\s*[–—-]\s*(\d+(?:[.,]\d+)?)")
_FRACTION_RE = re.compile(r"^(\d+)\s*/\s*(\d+)\s*(.*)$", re.DOTALL)
_ISO_DURATION_RE = re.compile(r"^PT(?:(\d+)H)?(?:(\d+)M)?$")


def _plain(text: str) -> str:
    """Раскрыть HTML-сущности, убрать теги, схлопнуть пробелы внутри строки."""
    text = _BR_RE.sub("\n", text)
    text = _TAG_RE.sub("", text)
    text = unescape(text).replace("\xa0", " ")
    lines = [re.sub(r"[ \t]+", " ", line).strip() for line in text.split("\n")]
    return "\n".join(lines).strip()


def _plain_inline(text: str) -> str:
    return re.sub(r"\s+", " ", _plain(text)).strip()


def _jsonld_blocks(html: str) -> list[dict[str, Any]]:
    blocks: list[dict[str, Any]] = []
    for match in _JSONLD_RE.finditer(html):
        try:
            payload = json.loads(match.group(1))
        except (json.JSONDecodeError, ValueError):
            continue
        if isinstance(payload, dict):
            blocks.append(payload)
        elif isinstance(payload, list):
            blocks.extend(item for item in payload if isinstance(item, dict))
    return blocks


def _find(blocks: list[dict[str, Any]], kind: str) -> dict[str, Any] | None:
    return next((block for block in blocks if block.get("@type") == kind), None)


def _decimal_text(text: str | None) -> str | None:
    """Первое число из строки как строка Decimal; None, если числа нет."""
    if not text:
        return None
    match = _NUMBER_RE.search(text)
    if not match:
        return None
    try:
        value = Decimal(match.group(0).replace(",", "."))
    except InvalidOperation:
        return None
    normalized = format(value.normalize(), "f")
    return normalized


def _parse_quantity(text: str) -> tuple[str | None, str | None]:
    """«600 г» -> ("600", "г"); «1/2 стакана» -> ("0.5", "стакана").

    «по вкусу», «щепотка» и прочее без числа -> (None, None): исходный текст
    остаётся в quantity_text.
    """
    cleaned = _plain_inline(text)
    if not cleaned:
        return None, None
    fraction = _FRACTION_RE.match(cleaned)
    if fraction:
        try:
            value = Decimal(fraction.group(1)) / Decimal(fraction.group(2))
        except (InvalidOperation, ZeroDivisionError):
            return None, None
        unit = fraction.group(3).strip() or None
        return format(value.normalize(), "f"), unit
    number = _NUMBER_RE.match(cleaned)
    if not number:
        return None, None
    value = Decimal(number.group(0).replace(",", "."))
    unit = cleaned[number.end():].strip() or None
    return format(value.normalize(), "f"), unit


def _minutes(value: Any) -> int | None:
    if not isinstance(value, str):
        return None
    match = _ISO_DURATION_RE.match(value.strip())
    if not match:
        return None
    hours = int(match.group(1) or 0)
    minutes = int(match.group(2) or 0)
    total = hours * 60 + minutes
    return total or None


def _servings(yield_raw: Any, html: str, issues: list[str]) -> Servings:
    unit_match = _QUANTITY_UNIT_RE.search(html)
    unit = _plain_inline(unit_match.group(1)) if unit_match else None
    portions_match = _BASE_PORTIONS_RE.search(html)
    widget = portions_match.group(1) if portions_match else None
    text = str(yield_raw).strip() if yield_raw is not None else None

    if text:
        ranged = _RANGE_RE.match(text)
        if ranged:
            low = _decimal_text(ranged.group(1))
            high = _decimal_text(ranged.group(2))
            issues.append(f"servings_range: {text}")
            return Servings(min=low, max=high, base=None, unit_text=unit,
                            source_text=f"{text} {unit}".strip() if unit else text)
        single = _decimal_text(text)
        if single is not None:
            base = single
            source_text = f"{text} {unit}".strip() if unit else text
            if widget is not None and _decimal_text(widget) != single:
                issues.append(f"servings_widget_mismatch: jsonld={text} widget={widget}")
            return Servings(min=single, max=single, base=base, unit_text=unit,
                            source_text=source_text)

    if widget is not None:
        value = _decimal_text(widget)
        source_text = f"{widget} {unit}".strip() if unit else widget
        return Servings(min=value, max=value, base=value, unit_text=unit, source_text=source_text)

    return Servings(unit_text=unit, source_text=text)


def _html_ingredients(html: str) -> list[IngredientLine]:
    rows: list[IngredientLine] = []
    for chunk in _INGREDIENT_ITEM_RE.finditer(html):
        body = chunk.group(1)
        name_match = _INGREDIENT_NAME_RE.search(body)
        if name_match is None:
            continue
        name = _plain_inline(name_match.group(1))
        if not name:
            continue
        quantity_match = _BASE_QUANTITY_RE.search(body)
        quantity_text = _plain_inline(quantity_match.group(1)) if quantity_match else None
        quantity, unit = _parse_quantity(quantity_text or "")
        rows.append(IngredientLine(name=name, quantity_text=quantity_text or None,
                                   quantity=quantity, unit=unit))
    return rows


def _dedupe_copies(rows: list[IngredientLine]) -> list[IngredientLine]:
    """Десктопный и мобильный блоки дублируют пары «имя+количество»."""
    if not rows:
        return rows
    signature = [(row.name, row.quantity_text) for row in rows]
    half = len(rows) // 2
    if half and signature[:half] == signature[half:]:
        return rows[:half]
    seen: set[tuple[str, str | None]] = set()
    unique: list[IngredientLine] = []
    for row in rows:
        key = (row.name, row.quantity_text)
        if key in seen:
            continue
        seen.add(key)
        unique.append(row)
    return unique


def _jsonld_ingredients(raw: Any) -> list[IngredientLine]:
    rows: list[IngredientLine] = []
    for line in raw if isinstance(raw, list) else []:
        text = _plain_inline(str(line))
        if not text:
            continue
        name, separator, rest = text.partition(": ")
        if not separator:
            name, rest = text, ""
        quantity_text = rest.strip() or None
        quantity, unit = _parse_quantity(quantity_text or "")
        rows.append(IngredientLine(name=name.strip(), quantity_text=quantity_text,
                                   quantity=quantity, unit=unit))
    return rows


def _nutrition(jsonld: dict[str, Any], html: str, issues: list[str]) -> Nutrition:
    raw = jsonld.get("nutrition")
    if isinstance(raw, dict):
        text = NutritionSourceText(
            calories=raw.get("calories"),
            protein=raw.get("proteinContent"),
            fat=raw.get("fatContent"),
            carbs=raw.get("carbohydrateContent"),
            fiber=raw.get("fiberContent"),
        )
        return Nutrition(
            basis="per_100g",
            calories_kcal=_decimal_text(text.calories),
            protein_g=_decimal_text(text.protein),
            fat_g=_decimal_text(text.fat),
            carbs_g=_decimal_text(text.carbs),
            fiber_g=_decimal_text(text.fiber),
            source_text=text,
        )

    if not _HTML_NUTRITION_RE.search(html):
        return Nutrition()
    values: dict[str, str] = {}
    for match in _NUTRITION_ITEM_RE.finditer(html):
        values[match.group(1)] = _plain_inline(match.group(2))
    if not values:
        return Nutrition()
    issues.append("nutrition_from_html")
    return Nutrition(
        basis="per_100g",
        calories_kcal=_decimal_text(values.get("Калории")),
        protein_g=_decimal_text(values.get("Белки")),
        fat_g=_decimal_text(values.get("Жиры")),
        carbs_g=_decimal_text(values.get("Углеводы")),
        fiber_g=_decimal_text(values.get("Клетчатка")),
        source_text=NutritionSourceText(
            calories=values.get("Калории"), protein=values.get("Белки"),
            fat=values.get("Жиры"), carbs=values.get("Углеводы"),
            fiber=values.get("Клетчатка"),
        ),
    )


def _absolute(url: str) -> str:
    url = unescape(url).strip()
    if url.startswith(("http://", "https://")):
        return url
    return BASE_URL + url if url.startswith("/") else f"{BASE_URL}/{url}"


def _tags(html: str, jsonld: dict[str, Any], crumbs: dict[str, Any] | None) -> RecipeTags:
    site = [
        TagRef(name=_plain_inline(name), url=_absolute(url))
        for url, name in _SITE_TAG_RE.findall(html)
        if _plain_inline(name)
    ]
    collections = [
        TagRef(name=_plain_inline(name), url=_absolute(url))
        for url, name in _COLLECTION_RE.findall(html)
        if _plain_inline(name)
    ]
    category = _plain_inline(str(jsonld.get("recipeCategory") or "")) or None
    breadcrumbs: list[str] = []
    if crumbs is not None:
        items = crumbs.get("itemListElement") or []
        names = [
            _plain_inline(str(item.get("name") or ""))
            for item in items if isinstance(item, dict)
        ]
        names = [name for name in names if name]
        breadcrumbs = names[1:-1] if len(names) > 2 else []

    ordered: list[str] = []
    for name in [*(tag.name for tag in site), category, *(tag.name for tag in collections)]:
        if name and name not in ordered:
            ordered.append(name)
    return RecipeTags(site=site, category=category, collections=collections,
                      breadcrumbs=breadcrumbs, all=ordered)


def _image(jsonld: dict[str, Any]) -> RecipeImageRef | None:
    value = jsonld.get("image")
    if isinstance(value, list):
        value = value[0] if value else None
    if isinstance(value, dict):
        value = value.get("url")
    if not isinstance(value, str) or not value.strip():
        return None
    return RecipeImageRef(source_url=_absolute(_plain_inline(value)))


def _rating(jsonld: dict[str, Any]) -> Rating | None:
    raw = jsonld.get("aggregateRating")
    if not isinstance(raw, dict):
        return None
    value = raw.get("ratingValue")
    count = raw.get("ratingCount")
    return Rating(
        value=_decimal_text(str(value)) if value is not None else None,
        count=int(count) if isinstance(count, int) else None,
    )


def _slug(url: str) -> str:
    match = _SLUG_RE.search(url.split("?", 1)[0])
    if match is None:
        return re.sub(r"[^a-z0-9]+", "-", url.rsplit("/", 1)[-1]).strip("-") or "recipe"
    return match.group(1)


def parse_recipe(
    html: str, *, url: str, section: SectionRef, fetched_at: datetime, content_hash: str,
) -> ScrapedRecipe | None:
    """Разобрать страницу рецепта. None — JSON-LD Recipe отсутствует (статья)."""
    blocks = _jsonld_blocks(html)
    recipe = _find(blocks, "Recipe")
    if recipe is None:
        return None

    issues: list[str] = []
    title = _plain_inline(str(recipe.get("name") or ""))
    if not title:
        issues.append("нет названия")

    description = _plain(str(recipe.get("description") or ""))
    description = re.sub(r"\n{2,}", "\n\n", description)

    html_rows = _dedupe_copies(_html_ingredients(html))
    jsonld_rows = _jsonld_ingredients(recipe.get("recipeIngredient"))
    if html_rows:
        ingredients = html_rows
        if jsonld_rows and len(html_rows) != len(jsonld_rows):
            issues.append(
                f"ingredients_count_mismatch: html={len(html_rows)} jsonld={len(jsonld_rows)}"
            )
    else:
        ingredients = jsonld_rows
        if jsonld_rows:
            issues.append("ingredients_from_jsonld")

    steps: list[Step] = []
    for index, raw_step in enumerate(recipe.get("recipeInstructions") or [], start=1):
        text = raw_step.get("text") if isinstance(raw_step, dict) else raw_step
        cleaned = _plain(str(text or ""))
        if cleaned:
            steps.append(Step(number=index, text=cleaned))

    servings = _servings(recipe.get("recipeYield"), html, issues)
    if servings.base is None and not issues_has(issues, "servings_range"):
        issues.append("servings_unknown")

    image = _image(recipe)
    recipe_id = _RECIPE_ID_RE.search(html)
    author = recipe.get("author")
    author_name = author.get("name") if isinstance(author, dict) else author
    published = recipe.get("datePublished")

    return ScrapedRecipe(
        source_id=str(recipe_id.group(1)) if recipe_id else _slug(url),
        slug=_slug(url),
        url=url.split("?", 1)[0],
        section=section,
        fetched_at=fetched_at.astimezone().isoformat() if fetched_at.tzinfo is None
        else fetched_at.isoformat(),
        content_hash=content_hash,
        title=title,
        description=description,
        author=_plain_inline(str(author_name)) if author_name else None,
        published_at=str(published) if published else None,
        timing=Timing(
            prep_min=_minutes(recipe.get("prepTime")),
            cook_min=_minutes(recipe.get("cookTime")),
            total_min=_minutes(recipe.get("totalTime")),
        ),
        servings=servings,
        ingredients=ingredients,
        steps=steps,
        nutrition=_nutrition(recipe, html, issues),
        tags=_tags(html, recipe, _find(blocks, "BreadcrumbList")),
        image=image,
        rating=_rating(recipe),
        issues=issues,
    )


def issues_has(issues: list[str], prefix: str) -> bool:
    return any(issue.startswith(prefix) for issue in issues)


def parse_pager_max(html: str) -> int:
    """Максимальный номер страницы из пейджера; без пейджера — ValueError."""
    pages = [int(match) for match in _PAGER_RE.findall(html)]
    if not pages:
        raise ValueError("не удалось прочитать пейджер: номера страниц не найдены")
    return max(pages)


def card_links(html: str) -> list[str]:
    """Абсолютные ссылки карточек списка без фильтра по URL, без повторов."""
    found = _CARD_LINK_RE.findall(html) + _CARD_LINK_ALT_RE.findall(html)
    links: list[str] = []
    for href in found:
        url = _absolute(href)
        if url not in links:
            links.append(url)
    return links
