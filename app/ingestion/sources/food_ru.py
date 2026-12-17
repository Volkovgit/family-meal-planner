"""Адаптер food.ru: разбор JSON-LD @type=Recipe из сохранённой страницы.

Приоритет — структурированные данные; HTML используется только для проверки
расхождений (h1 vs name) и пометки основания КБЖУ. Неизвестное — None + issue,
ничего не выдумывается: инструменты, масса готового выхода/порции источником
не сообщаются и остаются None.
"""
from __future__ import annotations

import json
import re
from decimal import Decimal, InvalidOperation
from html import unescape
from pathlib import Path
from typing import Any, Literal

from app.log import get_logger
from app.services.contracts import (
    IngredientRaw,
    MetadataRaw,
    Nutrients,
    NutritionRaw,
    RawRecipe,
    SourceArtifact,
    ToolsRaw,
)

log = get_logger(__name__)

_JSONLD_RE = re.compile(
    r'<script[^>]*type="application/ld\+json"[^>]*>(.*?)</script>', re.DOTALL | re.IGNORECASE
)
_H1_RE = re.compile(r"<h1[^>]*>(.*?)</h1>", re.DOTALL | re.IGNORECASE)
_TAG_RE = re.compile(r"<[^>]+>")
_NUMBER_RE = re.compile(r"\d+(?:[.,]\d+)?")
# Хвост строки: «100 г», «1/2 стакана», «1 1/2 стакана», «200 г» после «5%».
_QUANTITY_TAIL_RE = re.compile(
    r"(?P<qty>(?:\d+\s+)?\d+/\d+|\d+(?:[.,]\d+)?)\s*(?P<unit>[^\d\s][^\d]*)?$"
)
_TO_TASTE_RE = re.compile(r"\bпо вкусу\b", re.IGNORECASE)

_BASIS_MARKER = "Калорийность рассчитана для сырых продуктов."
_BASIS_TEXT = "Калорийность рассчитана для сырых продуктов."


def _to_decimal(text: str) -> Decimal | None:
    match = _NUMBER_RE.search(text)
    if not match:
        return None
    try:
        return Decimal(match.group(0).replace(",", "."))
    except InvalidOperation:
        return None


def _tail_parts(text: str) -> tuple[str, str, str | None] | None:
    match = _QUANTITY_TAIL_RE.search(text)
    if match is None:
        return None
    name = text[:match.start()].strip()
    if not name:
        return None
    unit = (match.group("unit") or "").strip() or None
    return name, match.group("qty").strip(), unit


def _parse_ingredient(line: str) -> tuple[IngredientRaw, str | None]:
    """Разбор строки вида «Овсянка 100 г». Неизвестное количество — None + issue."""
    display = line.strip()
    if _TO_TASTE_RE.search(display):
        name = _TO_TASTE_RE.sub("", display).strip(" ,.;") or display
        issue = f"quantity_unspecified:{display}"
        return (
            IngredientRaw(name=name, original_display=display),
            issue,
        )
    grams: str | None = None
    source = display
    if "=" in display:
        # food.ru: «1 шт. = 210 г», «3 ст. л. = 51 г». Граммовка — отдельное поле.
        source, grams_text = display.split("=", 1)
        number = _NUMBER_RE.search(grams_text)
        grams = number.group(0) if number is not None else None
    parts = _tail_parts(source)
    if parts is None:
        return (
            IngredientRaw(name=display, original_display=display),
            f"quantity_unparsed:{display}",
        )
    name, quantity, unit = parts
    return (
        IngredientRaw(
            name=name,
            quantity_text=quantity,
            unit_text=unit,
            grams_equivalent_text=grams,
            original_display=display,
        ),
        None,
    )


def _extract_jsonld_recipe(html: str) -> dict[str, Any] | None:
    for block in _JSONLD_RE.findall(html):
        try:
            data = json.loads(block)
        except json.JSONDecodeError:
            continue
        candidates = data if isinstance(data, list) else [data]
        for item in candidates:
            if isinstance(item, dict) and item.get("@type") == "Recipe":
                return item
    return None


def _extract_h1(html: str) -> str | None:
    match = _H1_RE.search(html)
    if not match:
        return None
    text = unescape(_TAG_RE.sub("", match.group(1))).strip()
    return text or None


class FoodRuParser:
    """Парсер карточек food.ru по структуре из data/source-checks/food_ru.md."""

    parser_version = "1"

    def parse(self, artifact: SourceArtifact) -> RawRecipe:
        html = Path(artifact.local_path).read_text(encoding="utf-8")
        recipe = RawRecipe(
            source=artifact.source,
            source_id=artifact.source_id,
            url=artifact.url,
            fetched_at=artifact.fetched_at,
            content_hash=artifact.content_hash,
            parser_version=self.parser_version,
            artifact_path=artifact.local_path,
        )
        ld = _extract_jsonld_recipe(html)
        if ld is None:
            recipe.issues.append("no_jsonld")
            log.warning("no JSON-LD Recipe in %s", artifact.local_path)
            return recipe

        title = ld.get("name")
        if isinstance(title, str) and title.strip():
            recipe.title_ru = title.strip()
        else:
            recipe.issues.append("no_title")
        description = ld.get("description")
        if isinstance(description, str):
            recipe.description = unescape(_TAG_RE.sub("", description)).strip()

        h1 = _extract_h1(html)
        if h1 is not None and recipe.title_ru is not None and h1 != recipe.title_ru:
            recipe.issues.append(f"title_mismatch_html:{h1!r}!={recipe.title_ru!r}")

        servings = ld.get("recipeYield")
        if isinstance(servings, str) and servings.strip():
            recipe.servings_raw = servings.strip()
        elif isinstance(servings, (int, float)):
            recipe.servings_raw = str(servings)
        else:
            recipe.issues.append("no_servings")

        prep = ld.get("prepTime")
        total = ld.get("totalTime")
        recipe.metadata_raw = MetadataRaw(
            total_min_raw=total if isinstance(total, str) else None,
            active_min_raw=prep if isinstance(prep, str) else None,
            tags=[
                str(v)
                for v in (ld.get("recipeCategory"), ld.get("recipeCuisine"))
                if isinstance(v, str) and v.strip()
            ],
        )

        ingredients = ld.get("recipeIngredient")
        if isinstance(ingredients, list):
            for line in ingredients:
                if not isinstance(line, str) or not line.strip():
                    recipe.issues.append(f"ingredient_not_a_string:{line!r}")
                    continue
                parsed, issue = _parse_ingredient(line)
                recipe.ingredients_raw.append(parsed)
                if issue is not None:
                    recipe.issues.append(issue)
        else:
            recipe.issues.append("no_ingredients")

        steps = ld.get("recipeInstructions")
        if isinstance(steps, list):
            def _pos(step: dict[str, Any]) -> int:
                position = step.get("position")
                return position if isinstance(position, int) else 0

            ordered = sorted(
                (s for s in steps if isinstance(s, dict)),
                key=_pos,
            )
            for step in ordered:
                text = step.get("text")
                if isinstance(text, str) and text.strip():
                    recipe.steps_raw.append(text.strip())
            for step in steps:
                if isinstance(step, str) and step.strip():
                    recipe.steps_raw.append(step.strip())
        if not recipe.steps_raw:
            recipe.issues.append("no_steps")

        tool = ld.get("tool")
        if isinstance(tool, list) and tool:
            names = [
                str(t.get("name")) for t in tool if isinstance(t, dict) and t.get("name")
            ]
            recipe.tools_raw = ToolsRaw(names=names or None, mention="json-ld tool")
        else:
            recipe.tools_raw = ToolsRaw(names=None)  # источник инструменты не сообщает

        recipe.nutrition_raw = self._parse_nutrition(ld, html, recipe.issues)
        # cooked_yield_g_raw / portion_weight_g_raw: источник не даёт — None, не догадка.
        log.info(
            "parsed %s: %d ingredients, %d steps, %d issues",
            artifact.source_id, len(recipe.ingredients_raw), len(recipe.steps_raw),
            len(recipe.issues),
        )
        return recipe

    def _parse_nutrition(
        self, ld: dict[str, Any], html: str, issues: list[str]
    ) -> list[NutritionRaw]:
        nutrition = ld.get("nutrition")
        if not isinstance(nutrition, dict):
            issues.append("no_nutrition")
            return []
        raw_map = {
            "kcal": nutrition.get("calories"),
            "protein_g": nutrition.get("proteinContent"),
            "fat_g": nutrition.get("fatContent"),
            "carbs_g": nutrition.get("carbohydrateContent"),
        }
        values: dict[str, Decimal] = {}
        for key, raw in raw_map.items():
            if not isinstance(raw, str):
                if key == "kcal":
                    issues.append(f"nutrition_missing:{key}")
                continue
            number = _to_decimal(raw)
            if number is None:
                issues.append(f"nutrition_unparsed:{key}={raw!r}")
                continue
            values[key] = number
        if "kcal" not in values:
            return []  # Калорийность обязательна; неизвестные БЖУ не заменяются нулём.
        if _BASIS_MARKER in html:
            basis: Literal["per_100g_raw", "unknown"] = "per_100g_raw"
            basis_text = _BASIS_TEXT
        else:
            basis = "unknown"
            basis_text = None
            issues.append("nutrition_basis_unknown")
        return [
            NutritionRaw(
                values=Nutrients(
                    kcal=values["kcal"],
                    protein_g=values.get("protein_g"),
                    fat_g=values.get("fat_g"),
                    carbs_g=values.get("carbs_g"),
                ),
                basis=basis,
                basis_text=basis_text,
            )
        ]
