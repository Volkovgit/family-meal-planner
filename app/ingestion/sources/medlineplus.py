"""MedlinePlus: исходные ингредиенты, инструкции и Nutrition Facts готовой порции."""
from __future__ import annotations

import re
from collections.abc import Iterator
from decimal import Decimal
from html.parser import HTMLParser
from pathlib import Path

from app.log import get_logger
from app.services.contracts import (
    IngredientRaw,
    MetadataRaw,
    Nutrients,
    NutritionRaw,
    RawRecipe,
    SourceArtifact,
)

log = get_logger(__name__)
_NUMBER = r"(\d+(?:\.\d+)?|\.\d+)"
_VOID = {"area", "base", "br", "col", "embed", "hr", "img", "input", "link", "meta", "param",
         "source", "track", "wbr"}
_QUANTITY = re.compile(
    r"^(\d+/\d+|\d+(?:\.\d+)?(?:\s+(?:and\s+)?\d+/\d+)?)(?:\s+|$)(.*)$"
)
_UNITS = re.compile(
    r"^(fluid ounces?|fl\.?\s*oz\.?|tablespoons?|teaspoons?|tbsp|tsp|cups?|pounds?|lbs?|"
    r"ounces?|oz|grams?|kilograms?|milliliters?|liters?|g|kg|ml|l|cloves?|slices?|stalks?|"
    r"heads?|cans?|packages?|bunches?)\b\s*(.*)$", re.IGNORECASE,
)


class _Node:
    def __init__(self, tag: str = "", attrs: dict[str, str | None] | None = None,
                 parent: _Node | None = None) -> None:
        self.tag = tag
        self.attrs = attrs or {}
        self.parent = parent
        self.children: list[_Node | str] = []

    def text(self) -> str:
        return " ".join(" ".join(
            child.text() if isinstance(child, _Node) else child for child in self.children
        ).split())

    def walk(self) -> Iterator[_Node]:
        yield self
        for child in self.children:
            if isinstance(child, _Node):
                yield from child.walk()

    def cls(self, name: str) -> bool:
        return name in (self.attrs.get("class") or "").split()


class _Page(HTMLParser):
    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.sections: list[_Node] = []
        self.stack: list[_Node] = []

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        attributes = dict(attrs)
        if not self.stack and tag != "h1" and not {
            "recipe-info", "mp-content", "mp-nutrition",
        }.intersection((attributes.get("class") or "").split()):
            return
        node = _Node(tag, attributes, self.stack[-1] if self.stack else None)
        if self.stack:
            self.stack[-1].children.append(node)
        else:
            self.sections.append(node)
        if tag not in _VOID:
            self.stack.append(node)

    def handle_endtag(self, tag: str) -> None:
        for index in range(len(self.stack) - 1, -1, -1):
            if self.stack[index].tag == tag:
                del self.stack[index:]
                break

    def handle_data(self, data: str) -> None:
        if self.stack:
            self.stack[-1].children.append(data)


def _number(pattern: str, text: str) -> str | None:
    match = re.search(pattern, text, re.IGNORECASE)
    return match.group(1) if match else None


def _minutes(text: str) -> str | None:
    # The upper endpoint is retained for explicitly published waiting-time ranges.
    normalized = re.sub(r"\d+\s*(?:to|[-–])\s*(\d+)", r"\1", text)
    hours = _number(r"(\d+)\s*hours?", normalized)
    minutes = _number(r"(\d+)\s*minutes?", normalized)
    return str(int(hours or 0) * 60 + int(minutes or 0)) if hours or minutes else None


def _ingredient(line: str) -> IngredientRaw:
    match = _QUANTITY.fullmatch(line)
    quantity, rest = (match.group(1), match.group(2)) if match else (None, line)
    unit_match = _UNITS.fullmatch(rest)
    unit, name = (unit_match.group(1), unit_match.group(2)) if unit_match else (None, rest)
    return IngredientRaw(name=name or line, quantity_text=quantity, unit_text=unit,
                         original_display=line, optional=bool(re.search(r"\boptional\b", line, re.I)))


class MedlinePlusParser:
    parser_version = "1"

    def parse(self, artifact: SourceArtifact) -> RawRecipe:
        page = _Page()
        page.feed(Path(artifact.local_path).read_text(encoding="utf-8"))
        recipe = RawRecipe(
            source=artifact.source, source_id=artifact.source_id, url=artifact.url,
            fetched_at=artifact.fetched_at, content_hash=artifact.content_hash,
            parser_version=self.parser_version, artifact_path=artifact.local_path,
        )
        for section in page.sections:
            if section.tag == "h1":
                recipe.title_ru = section.text() or None
            elif section.cls("recipe-info"):
                info = section.text()
                recipe.servings_raw = _number(r"Number of Servings:\s*" + _NUMBER, info)
                total = re.search(r"Total time:\s*(.*?)\s*Number of Servings", info, re.I)
                recipe.metadata_raw = MetadataRaw(total_min_raw=_minutes(total.group(1)) if total else None)
            elif section.cls("mp-content"):
                for heading in section.walk():
                    if heading.tag != "h3" or heading.parent is None:
                        continue
                    if heading.text().lower() == "ingredients":
                        recipe.ingredients_raw = [
                            _ingredient(node.text()) for node in heading.parent.walk() if node.tag == "li"
                        ]
                    elif heading.text().lower() == "directions":
                        ordered = next((node for node in heading.parent.walk() if node.tag == "ol"), None)
                        if ordered is not None:
                            recipe.steps_raw = [node.text() for node in ordered.children
                                                if isinstance(node, _Node) and node.tag == "li"]
            elif section.cls("mp-nutrition"):
                text = section.text()
                serving = next((node.text() for node in section.walk() if node.cls("facts-serving-size")), "")
                mass = _number(_NUMBER + r"\s*(?:grams?|g)\b", serving)
                recipe.portion_weight_g_raw = mass
                values = {
                    "kcal": _number(r"Calories\s*" + _NUMBER, text),
                    "protein_g": _number(r"Protein\s*" + _NUMBER + r"\s*g", text),
                    "fat_g": _number(r"Total Fat\s*" + _NUMBER + r"\s*g", text),
                    "carbs_g": _number(r"Total Carbohydrate\s*" + _NUMBER + r"\s*g", text),
                }
                if values["kcal"] is not None:
                    recipe.nutrition_raw = [NutritionRaw(
                        values=Nutrients.model_validate(values), basis="per_portion", basis_text=serving,
                        reference_mass_g=Decimal(mass) if mass else None,
                    )]
                else:
                    recipe.issues.append("nutrition_incomplete")
        if not recipe.title_ru:
            recipe.issues.append("no_title")
        if not recipe.ingredients_raw:
            recipe.issues.append("no_ingredients")
        if not recipe.steps_raw:
            recipe.issues.append("no_steps")
        if not recipe.nutrition_raw and "nutrition_incomplete" not in recipe.issues:
            recipe.issues.append("no_nutrition")
        recipe.issues.append("tools_and_active_time_require_review")
        log.info("MedlinePlus parsed: source_id=%s ingredients=%s issues=%s",
                 artifact.source_id, len(recipe.ingredients_raw), recipe.issues)
        return recipe
