"""Импорт RawRecipe → Recipe (04 §2, §5).

- Готовые КБЖУ с basis per_100g_cooked/per_portion/per_recipe сохраняются
  без выдуманной массы; per_100g_raw уходит в source_notes, не выдаётся за cooked.
- Повторный импорт того же content_hash — no-op; изменённый hash поднимает
  revision, manual_overrides переносятся, затронутые поля — в issues.
"""
from __future__ import annotations

import hashlib
import re
from collections.abc import Callable
from decimal import ROUND_CEILING, Decimal, InvalidOperation
from pathlib import Path
from typing import Any

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.db.models import IngredientRow, RecipeRow
from app.log import get_logger
from app.services.contracts import (
    MEAL_LABELS,
    Ingredient,
    IngredientRaw,
    Meal,
    RawRecipe,
    Recipe,
    RecipeIngredient,
    RecipeMetadata,
    RecipeNutrition,
    SourceRef,
    Unit,
)
from app.services.recipes.matching import IngredientIndex

log = get_logger(__name__)

# resolve: сырая строка ингредиента → (ingredient_id, unit, количество) | None
ResolveIngredient = Callable[[IngredientRaw], "tuple[int, Unit, Decimal] | None"]

_UNITS: dict[str, tuple[Unit, int]] = {
    "g": ("g", 1), "г": ("g", 1), "грамм": ("g", 1),
    "грамма": ("g", 1), "граммов": ("g", 1),
    "kg": ("g", 1000), "кг": ("g", 1000),
    "килограмм": ("g", 1000), "килограмма": ("g", 1000), "килограммов": ("g", 1000),
    "ml": ("ml", 1), "мл": ("ml", 1),
    "l": ("ml", 1000), "л": ("ml", 1000),
    "литр": ("ml", 1000), "литра": ("ml", 1000), "литров": ("ml", 1000),
    "pcs": ("pcs", 1), "шт": ("pcs", 1),
    "штука": ("pcs", 1), "штуки": ("pcs", 1), "штук": ("pcs", 1),
}

_COMPARED_FIELDS = (
    "title_ru",
    "description",
    "image",
    "ingredients",
    "steps",
    "tool_ids",
    "base_servings",
    "portion_weight_g",
    "nutrition",
    "metadata",
)


def import_raw_recipe(
    session: Session, raw: RawRecipe, resolve_ingredient: ResolveIngredient
) -> Recipe:
    """Создать или обновить карточку по RawRecipe. Возвращает Recipe."""
    if raw.content_hash is None:
        raw = raw.model_copy(update={"content_hash": _content_hash(raw)})
    existing_row = _find_row(session, raw.source, raw.source_id)
    if existing_row is not None:
        existing = Recipe.model_validate_json(existing_row.document_json)
        if existing.source.content_hash == raw.content_hash:
            log.info("import no-op source=%s/%s (hash совпал)", raw.source, raw.source_id)
            return existing
        return _reimport(session, existing_row, existing, raw, resolve_ingredient)

    recipe = _build_recipe(raw, resolve_ingredient, recipe_id=0, revision=1)
    row = RecipeRow(
        id=None,
        source=raw.source,
        source_id=raw.source_id,
        revision=recipe.revision,
        status=recipe.status,
        document_json="",
    )
    session.add(row)
    session.flush()
    recipe = recipe.model_copy(update={"id": row.id})
    row.document_json = recipe.model_dump_json()
    log.info("import created recipe id=%s status=%s", row.id, recipe.status)
    return recipe


def import_jsonl(session: Session, path: Path | str) -> dict[str, object]:
    """Импортировать JSONL с RawRecipe. Отчёт {imported, noop, updated, errors}."""
    resolve = _default_resolver(session)
    report: dict[str, object] = {"imported": 0, "noop": 0, "updated": 0, "errors": []}
    errors: list[str] = report["errors"]  # type: ignore[assignment]
    for lineno, line in enumerate(Path(path).read_text(encoding="utf-8").splitlines(), 1):
        if not line.strip():
            continue
        try:
            raw = RawRecipe.model_validate_json(line)
            before = _find_row(session, raw.source, raw.source_id)
            old_hash: str | None = None
            if before is not None:
                old_hash = Recipe.model_validate_json(before.document_json).source.content_hash
            imported = import_raw_recipe(session, raw, resolve)
            if before is None:
                report["imported"] = int(report["imported"]) + 1  # type: ignore[call-overload]
            elif old_hash == imported.source.content_hash:
                report["noop"] = int(report["noop"]) + 1  # type: ignore[call-overload]
            else:
                report["updated"] = int(report["updated"]) + 1  # type: ignore[call-overload]
        except Exception as exc:
            log.error("import_jsonl строка %s: %s", lineno, exc)
            errors.append(f"строка {lineno}: {exc}")
    log.info(
        "import_jsonl: imported=%s noop=%s updated=%s errors=%s",
        report["imported"], report["noop"], report["updated"], len(errors),
    )
    return report


def _content_hash(raw: RawRecipe) -> str:
    return raw.content_hash or hashlib.sha256(
        raw.model_dump_json(exclude={"fetched_at", "content_hash", "artifact_path"}).encode("utf-8")
    ).hexdigest()


# ------------------------------------------------------------------ internals


def _find_row(session: Session, source: str, source_id: str) -> RecipeRow | None:
    stmt = select(RecipeRow).where(
        RecipeRow.source == source, RecipeRow.source_id == source_id
    )
    return session.scalars(stmt).first()


def _reimport(
    session: Session,
    row: RecipeRow,
    old: Recipe,
    raw: RawRecipe,
    resolve_ingredient: ResolveIngredient,
) -> Recipe:
    """Изменённый исходник: revision+1, manual_overrides переносятся."""
    new = _build_recipe(raw, resolve_ingredient, recipe_id=old.id, revision=old.revision + 1)
    changed = [
        f for f in _COMPARED_FIELDS
        if getattr(old, f) != getattr(new, f)
    ]
    issues = list(new.issues)
    issues.extend(f"изменено поле при реимпорте: {f}" for f in changed)
    # Ручные поправки не затираются импортом.
    status = "needs_review" if changed or old.status == "approved" else new.status
    payload = new.model_dump()
    old_payload = old.model_dump()
    for override in old.manual_overrides:
        parts = override.field.split(".")
        if parts[0] not in (*_COMPARED_FIELDS, "portion_rules", "scale_rules"):
            raise ValueError(f"неподдерживаемое поле manual_override: {override.field}")
        target: Any = payload
        original: Any = old_payload
        if parts[0] == "ingredients":
            # Ingredient order can change upstream; an indexed override must not move to another id.
            payload["ingredients"] = old_payload["ingredients"]
            continue
        for part in parts[:-1]:
            if isinstance(target, dict) and target.get(part) is None:
                target[part] = original[part]
            target = target[int(part)] if isinstance(target, list) else target[part]
            original = original[int(part)] if isinstance(original, list) else original[part]
        key = parts[-1]
        if isinstance(target, list):
            target[int(key)] = original[int(key)]
        else:
            target[key] = original[key]
    new = Recipe.model_validate(payload)
    recipe = new.model_copy(
        update={"manual_overrides": list(old.manual_overrides), "issues": issues,
                "status": status}
    )
    row.revision = recipe.revision
    row.status = recipe.status
    row.document_json = recipe.model_dump_json()
    log.info(
        "import reimport id=%s revision=%s changed=%s", old.id, recipe.revision, changed
    )
    return recipe


def _build_recipe(
    raw: RawRecipe, resolve_ingredient: ResolveIngredient, recipe_id: int, revision: int
) -> Recipe:
    issues: list[str] = list(raw.issues)

    title = raw.title_ru or ""
    if not raw.title_ru:
        issues.append("нет названия")

    ingredients: list[RecipeIngredient] = []
    for raw_ing in raw.ingredients_raw:
        try:
            resolved = resolve_ingredient(raw_ing)
        except ValueError as exc:
            issues.append(str(exc))
            continue
        if resolved is None:
            issues.append(f"ингредиент не сопоставлен: {raw_ing.name}")
            continue
        ingredient_id, unit, quantity = resolved
        ingredients.append(
            RecipeIngredient(
                ingredient_id=ingredient_id,
                quantity=quantity,
                unit=unit,
                original_display=raw_ing.original_display or raw_ing.quantity_text,
            )
        )

    combined: dict[int, RecipeIngredient] = {}
    for item in ingredients:
        previous = combined.get(item.ingredient_id)
        if previous is None:
            combined[item.ingredient_id] = item
        elif previous.unit == item.unit:
            combined[item.ingredient_id] = previous.model_copy(
                update={"quantity": previous.quantity + item.quantity}
            )
        else:
            issues.append(f"несовместимые единицы ingredient_id:{item.ingredient_id}")
    ingredients = list(combined.values())
    tool_ids = None if raw.tools_raw.names is None else list(raw.tools_raw.names)

    nutrition = _map_nutrition(raw, issues)

    metadata = _map_metadata(raw, issues)

    base_servings = _parse_leading_number(raw.servings_raw)
    if raw.servings_raw and base_servings is None:
        issues.append(f"не распознано число порций: {raw.servings_raw}")
    portion_weight = _parse_dec(raw.portion_weight_g_raw)
    if raw.portion_weight_g_raw and portion_weight is None:
        issues.append(f"не распознана масса порции: {raw.portion_weight_g_raw}")

    recipe = Recipe(
        id=recipe_id,
        revision=revision,
        status="raw",
        title_ru=title,
        description=raw.description,
        source=SourceRef(
            name=raw.source,
            source_id=raw.source_id,
            url=raw.url,
            fetched_at=raw.fetched_at,
            content_hash=raw.content_hash,
            parser_version=raw.parser_version,
            raw_ref=raw.artifact_path,
        ),
        ingredients=ingredients,
        tool_ids=tool_ids,
        steps=list(raw.steps_raw),
        base_servings=base_servings,
        portion_weight_g=portion_weight,
        nutrition=nutrition,
        metadata=metadata,
        issues=issues,
    )
    problems = recipe.approval_issues()
    issues.extend(
        problem for problem in problems
        if problem.startswith(("абсолютное количество", "КБЖУ "))
    )
    status = "needs_review" if problems else "raw"
    return recipe.model_copy(update={"status": status, "issues": issues})


def _map_nutrition(raw: RawRecipe, issues: list[str]) -> RecipeNutrition:
    """Только готовые формы (per_100g_cooked/per_portion) заполняют поля."""
    per_100g = None
    per_portion = None
    notes: list[str] = []
    portion_weight = _parse_dec(raw.portion_weight_g_raw)

    for nut in raw.nutrition_raw:
        if nut.basis == "per_100g_cooked":
            per_100g = nut.values
            mass = nut.reference_mass_g or portion_weight
            if mass is not None and per_portion is None:
                per_portion = nut.values.scaled(mass / Decimal(100))
        elif nut.basis == "per_portion":
            per_portion = nut.values
            mass = nut.reference_mass_g or portion_weight
            if mass is not None and per_100g is None:
                per_100g = nut.values.scaled(Decimal(100) / mass)
        elif nut.basis == "per_recipe":
            servings = nut.reference_servings or _parse_leading_number(raw.servings_raw)
            if servings is None:
                issues.append("КБЖУ на рецепт без числа порций")
                notes.append(f"per_recipe без порций: {nut.values}")
            else:
                per_portion = nut.values.scaled(Decimal(1) / servings)
                if portion_weight is not None and per_100g is None:
                    per_100g = per_portion.scaled(Decimal(100) / portion_weight)
        elif nut.basis == "per_100g_raw":
            # Сырые КБЖУ — исходные данные, не готовые (02 §2, 04 §3).
            notes.append(f"per_100g_raw (не cooked): {nut.values}")
        else:
            issues.append(f"КБЖУ с basis={nut.basis} не использованы")
            notes.append(f"basis={nut.basis}: {nut.values}")

    filled = per_100g is not None or per_portion is not None
    return RecipeNutrition(
        per_100g=per_100g,
        per_portion=per_portion,
        precision="source" if filled else "unknown",
        source_notes="; ".join(notes) if notes else None,
    )


_MEAL_BY_HINT: dict[str, Meal] = {
    **{meal: meal for meal in MEAL_LABELS},
    "завтрак": "zavtrak",
    "обед": "obed",
    "ужин": "uzhin",
    "дополнительный приём": "priem",
    "дополнительный прием": "priem",
    "перекус": "perekus",
    "перекусы": "perekus",
    "снек": "perekus",
}


def _map_metadata(raw: RawRecipe, issues: list[str]) -> RecipeMetadata:
    meal_types: list[Meal] = []
    for hint in raw.metadata_raw.meal_hints:
        meal = _MEAL_BY_HINT.get(hint.strip().casefold())
        if meal is None:
            issues.append(f"не распознан приём пищи: {hint}")
        elif meal not in meal_types:
            meal_types.append(meal)
    primary: Meal | None = meal_types[0] if meal_types else None
    total_min = _parse_min(raw.metadata_raw.total_min_raw)
    active_min = _parse_min(raw.metadata_raw.active_min_raw)
    if active_min is not None and total_min is not None and active_min > total_min:
        issues.append("active_min превышает total_min: требуется уточнение времени")
        active_min = None
    return RecipeMetadata(
        primary_meal=primary,
        meal_types=meal_types,
        tags=list(raw.metadata_raw.tags),
        total_min=total_min,
        active_min=active_min,
        allergens=list(raw.metadata_raw.allergens_raw),
        diet_tags=list(raw.metadata_raw.diet_hints),
    )


def _default_resolver(session: Session) -> ResolveIngredient:
    """Сопоставление по имени/алиасам справочника ingredients."""
    index = IngredientIndex(
        Ingredient.model_validate_json(row.document_json)
        for row in session.scalars(select(IngredientRow))
    )

    def resolve(raw_ing: IngredientRaw) -> tuple[int, Unit, Decimal] | None:
        ing = index.match([raw_ing.name])
        if ing is None:
            return None
        grams = _parse_dec(raw_ing.grams_equivalent_text)
        if grams is not None:
            return ing.id, "g", grams
        qty = _parse_dec(raw_ing.quantity_text)
        if qty is None:
            return None
        source_unit = (raw_ing.unit_text or "").strip().casefold().rstrip(".")
        conversion = _UNITS.get(source_unit)
        if conversion is None:
            raise ValueError(f"неизвестная единица ингредиента {raw_ing.name}: {raw_ing.unit_text!r}")
        unit, factor = conversion
        return ing.id, unit, qty * factor

    return resolve



def _parse_dec(text: str | None) -> Decimal | None:
    if not text:
        return None
    cleaned = text.strip().replace(",", ".")
    try:
        value = Decimal(cleaned)
    except InvalidOperation:
        return None
    return value if value.is_finite() and value > 0 else None


def _parse_leading_number(text: str | None) -> Decimal | None:
    """Первое число из строки вида «3 порции»; чистые числа — как _parse_dec."""
    if not text:
        return None
    direct = _parse_dec(text)
    if direct is not None:
        return direct
    match = re.search(r"\d+(?:[.,]\d+)?", text)
    return _parse_dec(match.group(0)) if match else None


def _parse_min(text: str | None) -> int | None:
    value = _parse_dec(text)
    if value is None:
        return None
    return int(value.to_integral_value(rounding=ROUND_CEILING))
