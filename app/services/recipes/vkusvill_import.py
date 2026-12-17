"""Импорт собранных ВкусВилл рецептов в каталог Recipe (спека §5).

Вход — JSON из data/vkusvill/recipes/. Приложение не импортирует пакет
tools (он не входит в wheel), поэтому здесь своя read-модель с
extra="ignore": новые поля сборщика не ломают импорт.

КБЖУ сайта — только на 100 г. На порцию они оцениваются по сумме
граммовок рецепта: precision="estimated" и явный issue. Без граммовок
догадки нет — рецепт остаётся needs_review.
"""
from __future__ import annotations

import json
from datetime import UTC, datetime
from decimal import Decimal, InvalidOperation
from pathlib import Path
from typing import Any

from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.db.models import RecipeRow
from app.log import get_logger
from app.services.contracts import (
    Ingredient,
    Meal,
    Nutrients,
    Recipe,
    RecipeImage,
    RecipeIngredient,
    RecipeMetadata,
    RecipeNutrition,
    SourceRef,
    Unit,
)
from app.services.recipes.matching import IngredientIndex
from app.services.recipes.service import CatalogService

log = get_logger(__name__)

SOURCE = "vkusvill"
OTHER_DEPARTMENT = "прочее"
ESTIMATE_NOTE = "КБЖУ на порцию оценены по сумме граммовок рецепта"

# Issues сборщика про доставку контента, а не про данные рецепта: не мешают утверждению.
# Всё, что начинается с "image_", считается косметическим (спека §5).
_COSMETIC_ISSUE_PREFIXES: tuple[str, ...] = ("image_",)
_COSMETIC_ISSUES: frozenset[str] = frozenset({"image_download_failed"})

_UNIT_TO_MODEL: dict[str, tuple[Unit, Decimal]] = {
    "г": ("g", Decimal(1)), "g": ("g", Decimal(1)), "гр": ("g", Decimal(1)),
    "кг": ("g", Decimal(1000)), "kg": ("g", Decimal(1000)),
    "мл": ("ml", Decimal(1)), "ml": ("ml", Decimal(1)),
    "л": ("ml", Decimal(1000)), "l": ("ml", Decimal(1000)),
    "ч. л.": ("ml", Decimal(5)), "ч.л.": ("ml", Decimal(5)),
    "ст. л.": ("ml", Decimal(15)), "ст.л.": ("ml", Decimal(15)),
    "шт": ("pcs", Decimal(1)), "шт.": ("pcs", Decimal(1)),
    "кус.": ("pcs", Decimal(1)), "кус": ("pcs", Decimal(1)),
    "кусок": ("pcs", Decimal(1)), "ломтик": ("pcs", Decimal(1)),
    "зуб.": ("pcs", Decimal(1)), "лист.": ("pcs", Decimal(1)),
    "пучок": ("g", Decimal(50)), "щепотка": ("g", Decimal(1)),
    "веточка": ("g", Decimal(3)),
}

# Масса для оценки КБЖУ: граммы на единицу измерения (спека §5.3).
_GRAMS_PER_UNIT: dict[str, Decimal] = {
    "г": Decimal(1), "g": Decimal(1), "гр": Decimal(1),
    "кг": Decimal(1000), "kg": Decimal(1000),
    "мл": Decimal(1), "ml": Decimal(1), "л": Decimal(1000), "l": Decimal(1000),
    "ч. л.": Decimal(5), "ч.л.": Decimal(5),
    "ст. л.": Decimal(15), "ст.л.": Decimal(15),
    "шт": Decimal(100), "шт.": Decimal(100),
    "кус.": Decimal(100), "кус": Decimal(100),
    "кусок": Decimal(100), "ломтик": Decimal(100),
    "зуб.": Decimal(5), "лист.": Decimal(1),
    "пучок": Decimal(50), "щепотка": Decimal(1), "веточка": Decimal(3),
}

_MEAL_BY_COLLECTION: dict[str, Meal] = {
    "на завтрак": "zavtrak",
    "на обед": "obed",
    "на ужин": "uzhin",
    "на перекус": "perekus",
    "перекус": "perekus",
}

# Служебные хвосты сайта: дублируют timing и nutrition (спека §5).
_SERVICE_MARKERS: tuple[str, ...] = (
    "итоговое время приготовления",
    "активное время готовки",
    "калорийность на 100 г",
    "время приготовления",
)


def clean_description(text: str) -> str:
    """Убрать служебные фразы источника из описания рецепта (спека §5).

    Сайт дописывает к описанию «Итоговое время приготовления…», «Активное
    время готовки…», «Калорийность на 100 г…» — эти данные уже есть в
    timing и nutrition. Всё от первого маркера до конца отрезается; пустые
    строки схлопываются. Если текста не осталось — возвращается пустая
    строка, догадки не подставляются.
    """
    if not text:
        return ""
    folded = text.casefold()
    cut = len(text)
    for marker in _SERVICE_MARKERS:
        index = folded.find(marker)
        if index != -1:
            cut = min(cut, index)
    collapsed: list[str] = []
    for line in text[:cut].splitlines():
        stripped = line.strip()
        if not stripped:
            if collapsed and collapsed[-1]:
                collapsed.append("")
            continue
        collapsed.append(stripped)
    while collapsed and not collapsed[-1]:
        collapsed.pop()
    return "\n".join(collapsed)


class _ReadModel(BaseModel):
    model_config = ConfigDict(extra="ignore")


class VkusvillIngredient(_ReadModel):
    name: str
    quantity_text: str | None = None
    quantity: str | None = None
    unit: str | None = None


class VkusvillServings(_ReadModel):
    min: str | None = None
    max: str | None = None
    base: str | None = None
    unit_text: str | None = None
    source_text: str | None = None


class VkusvillNutrition(_ReadModel):
    calories_kcal: str | None = None
    protein_g: str | None = None
    fat_g: str | None = None
    carbs_g: str | None = None
    fiber_g: str | None = None


class VkusvillTag(_ReadModel):
    name: str
    url: str | None = None


class VkusvillTags(_ReadModel):
    site: list[VkusvillTag] = Field(default_factory=list)
    category: str | None = None
    collections: list[VkusvillTag] = Field(default_factory=list)
    breadcrumbs: list[str] = Field(default_factory=list)
    all: list[str] = Field(default_factory=list)


class VkusvillImage(_ReadModel):
    source_url: str | None = None
    local_path: str | None = None


class VkusvillTiming(_ReadModel):
    prep_min: int | None = None
    cook_min: int | None = None
    total_min: int | None = None


class VkusvillStep(_ReadModel):
    number: int = 0
    text: str


class VkusvillRecipeFile(_ReadModel):
    """Карточка из data/vkusvill/recipes/<slug>.json."""

    schema_version: int = 1
    source: str = SOURCE
    source_id: str
    slug: str | None = None
    url: str | None = None
    fetched_at: str | None = None
    content_hash: str | None = None
    title: str = ""
    description: str = ""
    timing: VkusvillTiming = Field(default_factory=VkusvillTiming)
    servings: VkusvillServings = Field(default_factory=VkusvillServings)
    ingredients: list[VkusvillIngredient] = Field(default_factory=list)
    steps: list[VkusvillStep] = Field(default_factory=list)
    nutrition: VkusvillNutrition = Field(default_factory=VkusvillNutrition)
    tags: VkusvillTags = Field(default_factory=VkusvillTags)
    image: VkusvillImage | None = None
    issues: list[str] = Field(default_factory=list)


def split_issues(payload_issues: list[str]) -> tuple[list[str], list[str]]:
    """Разделить issues сборщика на блокирующие (blocking) и косметические (warnings).

    Недоступная картинка — проблема доставки контента, а не качества рецепта,
    поэтому `image_*` уходит в warnings и не мешает утверждению. Всё
    остальное (`servings_range`, `ingredients_count_mismatch`, …) относится
    к данным и остаётся блокирующим.
    """
    blocking: list[str] = []
    warnings: list[str] = []
    for issue in payload_issues:
        folded = issue.strip().casefold()
        if folded in _COSMETIC_ISSUES or folded.startswith(_COSMETIC_ISSUE_PREFIXES):
            warnings.append(issue)
        else:
            blocking.append(issue)
    return blocking, warnings


def _decimal(text: str | None) -> Decimal | None:
    if not text:
        return None
    try:
        value = Decimal(str(text).strip().replace(",", "."))
    except InvalidOperation:
        return None
    return value if value.is_finite() and value > 0 else None


def _grams(quantity: Decimal | None, unit: str | None) -> Decimal | None:
    if quantity is None or not unit:
        return None
    factor = _GRAMS_PER_UNIT.get(unit.strip().casefold())
    return quantity * factor if factor is not None else None


def _convert(quantity: Decimal | None, unit: str | None) -> tuple[Unit, Decimal] | None:
    """Количество и единица сборщика -> (unit модели, количество)."""
    if quantity is None:
        return None
    normalized = (unit or "").strip().casefold()
    if not normalized:
        return "pcs", quantity
    conversion = _UNIT_TO_MODEL.get(normalized)
    if conversion is None:
        return None
    model_unit, factor = conversion
    return model_unit, quantity * factor


def _fetched_at(text: str | None) -> datetime:
    if text:
        try:
            value = datetime.fromisoformat(text)
        except ValueError:
            pass
        else:
            return value if value.tzinfo is not None else value.replace(tzinfo=UTC)
    return datetime.now(UTC)


def _base_servings(servings: VkusvillServings, issues: list[str]) -> Decimal | None:
    base = _decimal(servings.base)
    if base is not None:
        return base
    low = _decimal(servings.min)
    high = _decimal(servings.max)
    if low is not None:
        text = servings.source_text or f"{servings.min}–{servings.max}"
        issues.append(f"порции — диапазон {text}: взята нижняя граница {servings.min}")
        return low
    if high is not None:
        return high
    return None


def _grams_sum(rows: list[VkusvillIngredient]) -> Decimal | None:
    total = Decimal(0)
    found = False
    for row in rows:
        amount = _grams(_decimal(row.quantity), row.unit)
        if amount is None:
            continue
        total += amount
        found = True
    return total if found else None


def _portion_nutrition(
    nutrition: VkusvillNutrition, servings: Decimal | None,
    grams: Decimal | None,
) -> RecipeNutrition:
    per_100g = None
    kcal = _decimal(nutrition.calories_kcal)
    if kcal is not None:
        per_100g = Nutrients(
            kcal=kcal,
            protein_g=_decimal(nutrition.protein_g),
            fat_g=_decimal(nutrition.fat_g),
            carbs_g=_decimal(nutrition.carbs_g),
        )
    if per_100g is None:
        return RecipeNutrition(precision="unknown",
                               source_notes="источник не дал КБЖУ")

    per_portion: Nutrients | None = None
    if grams is not None and servings is not None and servings > 0:
        factor = grams / Decimal(100) / servings
        per_portion = per_100g.scaled(factor)
        notes = (
            f"{ESTIMATE_NOTE}: {grams} г ингредиентов на {servings} порции "
            f"({per_100g.kcal} ккал/100 г × {grams} / 100 / {servings})"
        )
    else:
        notes = "КБЖУ только на 100 г; масса порции неизвестна — оценка не делалась"
    return RecipeNutrition(per_100g=per_100g, per_portion=per_portion,
                           precision="estimated", source_notes=notes)


def _meal_types(tags: VkusvillTags) -> list[Meal]:
    found: list[Meal] = []
    for tag in tags.collections:
        meal = _MEAL_BY_COLLECTION.get(tag.name.strip().casefold())
        if meal is not None and meal not in found:
            found.append(meal)
    return found


def _resolve_ingredients(
    session: Session, catalog: CatalogService, tag_rows: list[VkusvillIngredient],
    index: IngredientIndex, issues: list[str], warnings: list[str],
) -> tuple[list[RecipeIngredient], int]:
    """Сопоставить ингредиенты со справочником, создавая отсутствующие."""
    added = 0
    result: list[RecipeIngredient] = []
    combined: dict[int, RecipeIngredient] = {}
    for row in tag_rows:
        name = row.name.strip()
        if not name:
            continue
        quantity = _decimal(row.quantity)
        converted = _convert(quantity, row.unit)
        if converted is None:
            if quantity is None:
                warnings.append(f"ингредиент без количества: {name} ({row.quantity_text})")
                continue
            unit = row.unit or ""
            # Неизвестную единицу нельзя выдавать за штуки: это догадка.
            # Блокирующий issue не даёт утвердить карточку без ручной правки.
            issues.append(f"единица не распознана: {name} — {unit!r}")
            continue
        assert converted is not None
        model_unit, amount = converted
        found = index.match([name])
        if found is None:
            created = catalog.add_ingredient(Ingredient(
                id=0, name=name, unit=model_unit, department=OTHER_DEPARTMENT,
                source_notes="Создан импортом vkusvill",
            ))
            index.add(created)
            found = created
            added += 1
        ingredient = RecipeIngredient(
            ingredient_id=found.id, quantity=amount, unit=model_unit,
            original_display=row.quantity_text,
        )
        previous = combined.get(found.id)
        if previous is None:
            combined[found.id] = ingredient
        elif previous.unit == ingredient.unit:
            combined[found.id] = previous.model_copy(
                update={"quantity": previous.quantity + ingredient.quantity}
            )
        else:
            warnings.append(f"несовместимые единицы: {name}")
    result.extend(combined.values())
    return result, added


def _build_recipe(
    session: Session, catalog: CatalogService, payload: VkusvillRecipeFile,
    index: IngredientIndex,
) -> tuple[Recipe, int]:
    blocking, cosmetic = split_issues(payload.issues)
    issues = blocking
    warnings: list[str] = list(cosmetic)
    ingredients, added = _resolve_ingredients(
        session, catalog, payload.ingredients, index, issues, warnings,
    )
    servings = _base_servings(payload.servings, issues)
    nutrition = _portion_nutrition(
        payload.nutrition, servings, _grams_sum(payload.ingredients),
    )
    meals = _meal_types(payload.tags)
    total_min = payload.timing.total_min or payload.timing.prep_min
    recipe = Recipe(
        id=0, revision=1, status="needs_review",
        title_ru=payload.title.strip(),
        description=clean_description(payload.description),
        image=(RecipeImage(source_url=payload.image.source_url,
                           local_path=payload.image.local_path,
                           alt=payload.title.strip())
               if payload.image is not None else None),
        source=SourceRef(
            name=SOURCE, source_id=payload.source_id, url=payload.url,
            fetched_at=_fetched_at(payload.fetched_at),
            content_hash=payload.content_hash, parser_version="vkusvill-1",
        ),
        ingredients=ingredients,
        tool_ids=None,
        steps=[step.text.strip() for step in payload.steps if step.text.strip()],
        base_servings=servings,
        nutrition=nutrition,
        metadata=RecipeMetadata(
            primary_meal=meals[0] if meals else None,
            meal_types=meals,
            tags=list(payload.tags.all),
            total_min=total_min,
        ),
        issues=issues,
        import_warnings=warnings,
    )
    return recipe, added


def _load_files(directory: Path) -> list[Path]:
    folder = directory / "recipes"
    if folder.is_dir():
        return sorted(folder.glob("*.json"))
    return sorted(path for path in directory.glob("*.json") if path.name != "index.json")


def import_vkusvill_dir(
    session: Session, directory: Path, *, approve: bool = False,
) -> dict[str, Any]:
    """Импортировать все карточки каталога. Ошибка файла не отменяет остальные."""
    catalog = CatalogService(session)
    index = IngredientIndex(catalog.list_ingredients())
    report: dict[str, Any] = {
        "created": 0, "updated": 0, "noop": 0, "needs_review": 0,
        "approved": 0, "ingredients_added": 0, "errors": [],
    }
    errors: list[str] = report["errors"]
    existing = {
        (row.source, row.source_id): row
        for row in session.scalars(select(RecipeRow))
    }
    for path in _load_files(directory):
        try:
            payload = VkusvillRecipeFile.model_validate_json(
                path.read_text(encoding="utf-8")
            )
        except Exception as exc:
            errors.append(f"{path.name}: {exc}")
            log.warning("vkusvill import: %s не прочитан: %s", path.name, exc)
            continue
        try:
            row = existing.get((SOURCE, payload.source_id))
            if row is not None:
                stored = Recipe.model_validate_json(row.document_json)
                if stored.source.content_hash == payload.content_hash:
                    report["noop"] = int(report["noop"]) + 1
                    continue
                recipe, added = _build_recipe(session, catalog, payload, index)
                recipe = recipe.model_copy(update={
                    "id": stored.id, "revision": stored.revision + 1,
                })
                updated = catalog.update_recipe(recipe)
                refreshed = session.get(RecipeRow, updated.id)
                if refreshed is not None:
                    existing[(SOURCE, payload.source_id)] = refreshed
                report["ingredients_added"] = int(report["ingredients_added"]) + added
                report["updated"] = int(report["updated"]) + 1
                _finish(updated, approve, catalog, report)
                continue
            recipe, added = _build_recipe(session, catalog, payload, index)
            stored = catalog.add_recipe(recipe)
            refreshed = session.get(RecipeRow, stored.id)
            if refreshed is not None:
                existing[(SOURCE, payload.source_id)] = refreshed
            report["ingredients_added"] = int(report["ingredients_added"]) + added
            report["created"] = int(report["created"]) + 1
            _finish(stored, approve, catalog, report)
        except Exception as exc:
            errors.append(f"{path.name}: {exc}")
            log.warning("vkusvill import: %s не импортирован: %s", path.name, exc)
    log.info("vkusvill import: %s", {k: v for k, v in report.items() if k != "errors"})
    return report


def _finish(
    recipe: Recipe, approve: bool, catalog: CatalogService, report: dict[str, Any],
) -> None:
    if approve and recipe.status != "hidden" and not recipe.approval_issues():
        approved = catalog.approve_recipe(recipe.id)
        report["approved"] = int(report["approved"]) + 1
        _ = approved
        return
    report["needs_review"] = int(report["needs_review"]) + 1


def read_recipe_file(path: Path) -> VkusvillRecipeFile:
    return VkusvillRecipeFile.model_validate(json.loads(path.read_text(encoding="utf-8")))
