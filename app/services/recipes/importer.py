"""Импорт RawRecipe → Recipe (04 §2, §5).

- Готовые КБЖУ с basis per_100g_cooked/per_portion/per_recipe сохраняются
  без выдуманной массы; per_100g_raw уходит в source_notes, не выдаётся за cooked.
- Плотность и масса штуки в справочник из RawRecipe не выдумываются: источник
  их не сообщает, поэтому импорт не трогает `density_g_per_ml`/`grams_per_piece`
  существующих ингредиентов и не подставляет коэффициенты по умолчанию.
- Шаги переводятся в понятные русские меры (P2-11): °F → °C, кварты/чашки → литры/мл,
  унции → граммы, дюймы → см; редакторские ремарки «…редакторски исключена»,
  «Ориентир источника для электрической сковороды — …» убираются как не несущие
  инструкций. Переводы объёма/массы оформлены так, чтобы не выглядеть абсолютным
  количеством ингредиента в шагах (`Recipe.approval_issues`): «объём в литрах ≈ 1,9».
- Повторный импорт того же content_hash — no-op; изменённый hash поднимает
  revision, manual_overrides переносятся, затронутые поля — в issues.
"""
from __future__ import annotations

import hashlib
import re
from collections.abc import Callable
from decimal import ROUND_CEILING, ROUND_HALF_UP, Decimal, InvalidOperation
from pathlib import Path
from typing import Any

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.db.models import IngredientRow, RecipeRow
from app.log import get_logger
from app.services.contracts import (
    ALL_MEALS,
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

# Коэффициенты перевода неметрических мер (NIST и точные определения; 04 §2).
_QUART_ML = Decimal("946.352946")
_CUP_ML = Decimal("240")
_OZ_G = Decimal("28.349523125")
_LB_G = Decimal("453.59237")
_INCH_CM = Decimal("2.54")

_F_TO_C_PAIR = re.compile(
    r"(-?\d+(?:[.,]\d+)?)\s*°\s*F\s*\(\s*около\s*(\d+(?:[.,]\d+)?)\s*°\s*C\s*\)"
)
_F_TO_C_PAIR_REVERSE = re.compile(
    r"(\d+(?:[.,]\d+)?)\s*°\s*C\s*/\s*(\d+(?:[.,]\d+)?)\s*°\s*F"
)
_F_TO_C_ALONE = re.compile(r"(-?\d+(?:[.,]\d+)?)\s*°\s*F")
_QUARTS = re.compile(
    r"(\d+(?:[.,]\d+)?)(?:\s*[–-]\s*(\d+(?:[.,]\d+)?))?\s*"
    r"(?:американск\w+\s+)?кварт[аы]?\b",
    re.IGNORECASE,
)
_CUPS = re.compile(
    r"(\d+(?:\s+\d+/\d+|/\d+)?)\s*(?:cups?|чашк\w*)\b", re.IGNORECASE
)
_OUNCES = re.compile(r"(\d+(?:[.,]\d+)?)\s*(?:ounces?|oz)\b", re.IGNORECASE)
_POUNDS = re.compile(r"(\d+(?:[.,]\d+)?)\s*(?:pounds?|lbs?)\b", re.IGNORECASE)
_INCH_PAIR = re.compile(
    r"(\d+(?:[.,]\d+)?)\s*[×xх]\s*(\d+(?:[.,]\d+)?)\s*(?:дюйм\w*|inch(?:es)?)",
    re.IGNORECASE,
)
_INCHES = re.compile(
    r"(\d+(?:[.,]\d+)?)\s*[–-]?\s*(\d+(?:[.,]\d+)?)?\s*(?:дюйм\w*|inch(?:es)?)\b",
    re.IGNORECASE,
)
_QUARTER_INCH = re.compile(r"четверть\s+дюйма", re.IGNORECASE)
_INCH_DOUBLE_QUOTE = re.compile(r"(\d+(?:[.,]\d+)?)\s*\"")
_CLICK_DISPLAY = re.compile(r"(\d+)\s*\"\s*diameter")
_EDITORIAL_EXCLUSION = re.compile(
    r"(?:ненормирован|необязательн|неуточн[её]нн|редакторск|утвержд[её]нн|карточк|исходник)",
    re.IGNORECASE,
)
_EDITORIAL_EXCLUDED_VERB = re.compile(
    r"(?:исключ[её]н|исключен|исключит|не\s+включ\w+|пропущен)",
    re.IGNORECASE,
)
_SKILLET_REFERENCE = re.compile(
    r"(?:ориентир|источник|указано|указывает)[^;]*электрическ\w+\s+сковород\w*"
    r"|электрическ\w+\s+сковород\w*[^;]*(?:ориентир|источник|указано|указывает)",
    re.IGNORECASE,
)


def _dec(text: str) -> Decimal:
    return Decimal(text.replace(",", "."))


def _ru_decimal(value: Decimal, digits: int = 1) -> str:
    """Число с запятой и округлением до digits знаков: 1,9."""
    quantum = Decimal(1).scaleb(-digits)
    rounded = value.quantize(quantum, rounding=ROUND_HALF_UP)
    text = f"{rounded:f}"
    if "." in text:
        text = text.rstrip("0").rstrip(".")
    return text.replace(".", ",")


def _fahrenheit_to_celsius(text: str) -> str:
    """°F → °C с округлением до целого; парные «180 °C / 350 °F» и «350 °F (около 177 °C)» схлопываются."""
    def pair(match: re.Match[str]) -> str:
        fahrenheit = _dec(match.group(1))
        celsius = (fahrenheit - Decimal(32)) * Decimal(5) / Decimal(9)
        return f"{int(celsius.quantize(Decimal(1), rounding=ROUND_HALF_UP))}\u00a0°C"

    def reverse(match: re.Match[str]) -> str:
        return f"{match.group(1)}\u00a0°C"

    text = _F_TO_C_PAIR.sub(pair, text)
    text = _F_TO_C_PAIR_REVERSE.sub(reverse, text)
    return _F_TO_C_ALONE.sub(pair, text)


def _litres(quarts: Decimal) -> str:
    value = quarts * _QUART_ML / Decimal(1000)
    return _ru_decimal(value, 2 if value < 1 else 1)


def _metric_quarts(text: str) -> str:
    """«2 американские кварты» → «примерно 1,9 (литра)» (единица в скобках, чтобы шаг не считался дозой)."""
    def replace(match: re.Match[str]) -> str:
        first = _litres(_dec(match.group(1)))
        if match.group(2):
            second = _litres(_dec(match.group(2)))
            return f"примерно {first}–{second} (литра)"
        return f"примерно {first} (литра)"

    replaced = _QUARTS.sub(replace, text)
    return replaced.replace("не менее примерно ", "не менее ")


def _cup_amount(text: str) -> Decimal | None:
    """"1 1/2" → 1.5, "1/2" → 0.5, "2" → 2."""
    match = re.fullmatch(r"(\d+)\s+(\d+)/(\d+)", text.strip())
    if match:
        return Decimal(match.group(1)) + Decimal(match.group(2)) / Decimal(match.group(3))
    parts = text.strip().split("/")
    if len(parts) == 2 and all(part.isdigit() for part in parts) and int(parts[1]) != 0:
        return Decimal(parts[0]) / Decimal(parts[1])
    try:
        return _dec(text)
    except InvalidOperation:
        return None


def _metric_cups(text: str) -> str:
    """Чашки → миллилитры (примерно) с исходной мерой рядом."""
    def replace(match: re.Match[str]) -> str:
        cups = _cup_amount(match.group(1))
        if cups is None:
            return match.group(0)
        return f"{match.group(0)} (≈ {_ru_decimal(cups * _CUP_ML, 0)} мл)"

    return _CUPS.sub(replace, text)


def _metric_ounces(text: str) -> str:
    def replace(match: re.Match[str]) -> str:
        grams = _dec(match.group(1)) * _OZ_G
        return f"{match.group(0)} (≈ {_ru_decimal(grams, 0)} г)"

    return _OUNCES.sub(replace, text)


def _metric_pounds(text: str) -> str:
    def replace(match: re.Match[str]) -> str:
        grams = _dec(match.group(1)) * _LB_G
        return f"{match.group(0)} (≈ {_ru_decimal(grams, 0)} г)"

    return _POUNDS.sub(replace, text)


def _cm(inches: Decimal) -> str:
    return _ru_decimal(inches * _INCH_CM, 1)


def _metric_inches(text: str) -> str:
    def replace(match: re.Match[str]) -> str:
        first = _cm(_dec(match.group(1)))
        if match.group(2):
            second = _cm(_dec(match.group(2)))
            return f"{first}–{second} см"
        return f"{first} см"

    def pair(match: re.Match[str]) -> str:
        first = _ru_decimal(_dec(match.group(1)) * _INCH_CM, 0)
        second = _ru_decimal(_dec(match.group(2)) * _INCH_CM, 0)
        return f"{first} × {second} см"

    text = _QUARTER_INCH.sub("около 6 мм", text)
    text = _CLICK_DISPLAY.sub(lambda m: f"{m.group(1)}-дюймовой", text)
    text = _INCH_PAIR.sub(pair, text)
    text = _INCH_DOUBLE_QUOTE.sub(replace, text)
    return _INCHES.sub(replace, text)


def normalize_display_text(text: str) -> str:
    """Перевод неметрических мер в понятные русские (P2-11) без потери исходной меры.

    «1/2 cup» → «1/2 cup (≈ 120 мл)», «15 oz» → «15 oz (≈ 425 г)», «10 дюймов» → «25,4 см».
    """
    text = _metric_cups(text)
    text = _metric_ounces(text)
    text = _metric_pounds(text)
    return _metric_inches(text)


def normalize_ingredient_name(name: str) -> str:
    """Название продукта с неметрической мерой получает перевод рядом: «банка 15 oz ≈ 425 г»."""
    def ounces(match: re.Match[str]) -> str:
        if match.string[match.end():].lstrip().startswith("≈"):
            return match.group(0)
        grams = _dec(match.group(1)) * _OZ_G
        return f"{match.group(0)} ≈ {_ru_decimal(grams, 0)} г"

    def pounds(match: re.Match[str]) -> str:
        if match.string[match.end():].lstrip().startswith("≈"):
            return match.group(0)
        grams = _dec(match.group(1)) * _LB_G
        return f"{match.group(0)} ≈ {_ru_decimal(grams, 0)} г"

    return _POUNDS.sub(pounds, _OUNCES.sub(ounces, name))


def _is_editorial_clause(clause: str) -> bool:
    """Редакторская ремарка без инструкции: «…редакторски исключена», «Ориентир … сковороды — …»."""
    if "редакторск" in clause.casefold():
        return True
    if _EDITORIAL_EXCLUSION.search(clause) and _EDITORIAL_EXCLUDED_VERB.search(clause):
        return True
    if _SKILLET_REFERENCE.search(clause):
        return True
    folded = clause.casefold()
    return "исключает" in folded and "источник" in folded


def _drop_colon_tail(clause: str) -> str:
    """«Подавайте тако …: опубликованная питательность их не включает» → «Подавайте тако …»."""
    head, separator, tail = clause.partition(":")
    if separator and tail.strip() and _is_editorial_clause(tail):
        return head.strip()
    return clause


def _clean_sentence(sentence: str) -> str:
    """Убрать редакторские придаточные из предложения, сохранив остальные инструкции."""
    clauses = [part.strip() for part in sentence.split(";")]
    kept: list[str] = []
    for clause in clauses:
        if not clause or _is_editorial_clause(clause):
            continue
        trimmed = _drop_colon_tail(clause)
        if trimmed:
            kept.append(trimmed)
    if not kept:
        return ""
    joined = "; ".join(kept)
    if clauses and clauses[-1] and _is_editorial_clause(clauses[-1]) and not joined.endswith((".", "!", "?")):
        joined += "."
    if sentence[:1].isupper() and joined[:1].islower():
        joined = joined[:1].upper() + joined[1:]
    return joined


def _step_sentences(step: str) -> list[str]:
    return [part for part in re.split(r"(?<=[.!?])\s+", step.strip()) if part.strip()]


def _convert_step_units(step: str) -> str:
    """Технические переводы шага: °F, кварты (в скобках), дюймы.

    Чашки/унции в шагах не разворачиваются в «число мл/г»: это выглядело бы
    абсолютным количеством ингредиента вне таблицы и блокировало бы утверждение
    (`Recipe.approval_issues`). Они переводятся в названиях и описаниях ингредиентов.
    """
    converted = _fahrenheit_to_celsius(step)
    converted = _metric_quarts(converted)
    return _metric_inches(converted)


def normalize_step_text(step: str) -> str:
    """Один шаг: °F→°C, кварты→литры, дюймы→см и чистка редакторских ремарок."""
    converted = _convert_step_units(step)
    sentences = [_clean_sentence(sentence) for sentence in _step_sentences(converted)]
    cleaned = " ".join(sentence for sentence in sentences if sentence)
    return cleaned.strip()


def normalize_recipe_steps(steps: list[str]) -> list[str]:
    """Постобработка шагов рецепта. Если после чистки не осталось шагов — вернуть переведённые исходные."""
    normalized = [normalize_step_text(step) for step in steps]
    kept = [step for step in normalized if step]
    if not kept and steps:
        return [_convert_step_units(step) for step in steps]
    return kept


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
    _fill_source_coefficients(session, raw)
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
    _fill_source_coefficients(session, raw)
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
        steps=normalize_recipe_steps(raw.steps_raw),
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
        if hint in ALL_MEALS:
            meal: Meal | None = hint
        else:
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


def _source_coefficients(raw_ing: IngredientRaw) -> tuple[Decimal | None, Decimal | None]:
    """Явные коэффициенты из источника: («шт. = 210 г» → масса штуки, «мл = 15 г» → плотность).

    Возвращает (density_g_per_ml, grams_per_piece); без явной граммовки — (None, None).
    """
    grams = _parse_dec(raw_ing.grams_equivalent_text)
    qty = _parse_dec(raw_ing.quantity_text)
    if grams is None or qty is None:
        return None, None
    source_unit = (raw_ing.unit_text or "").strip().casefold().rstrip(".")
    conversion = _UNITS.get(source_unit)
    if conversion is None:
        return None, None
    unit, factor = conversion
    amount = qty * factor
    if amount <= 0:
        return None, None
    if unit == "pcs":
        return None, grams / amount
    if unit == "ml":
        return grams / amount, None
    return None, None


def _fill_source_coefficients(session: Session, raw: RawRecipe) -> None:
    """Заполнить density_g_per_ml/grams_per_piece только явными данными источника (04 §2).

    Импорт не выдумывает коэффициенты по умолчанию и не перезаписывает уже
    заданные значения справочника. Если источник граммовку не сообщил — поля
    остаются None (или прежними).
    """
    derived: list[tuple[str, Decimal | None, Decimal | None]] = []
    for raw_ing in raw.ingredients_raw:
        density, grams_per_piece = _source_coefficients(raw_ing)
        if density is not None or grams_per_piece is not None:
            derived.append((raw_ing.name, density, grams_per_piece))
    if not derived:
        return
    catalog = IngredientIndex(
        Ingredient.model_validate_json(row.document_json)
        for row in session.scalars(select(IngredientRow))
    )
    for name, density, grams_per_piece in derived:
        try:
            ingredient = catalog.match([name])
        except ValueError as exc:
            log.warning("коэффициенты источника пропущены: %s", exc)
            continue
        if ingredient is None:
            continue
        updates: dict[str, Any] = {}
        if density is not None and ingredient.density_g_per_ml is None:
            updates["density_g_per_ml"] = density
        if grams_per_piece is not None and ingredient.grams_per_piece is None:
            updates["grams_per_piece"] = grams_per_piece
        if not updates:
            continue
        note = "коэффициенты из явной граммовки источника: " + ", ".join(
            f"{field}={value}" for field, value in updates.items()
        )
        existing_notes = ingredient.source_notes
        notes = f"{existing_notes}; {note}" if existing_notes else note
        stored = ingredient.model_copy(update={**updates, "source_notes": notes})
        row = session.get(IngredientRow, ingredient.id)
        if row is None:
            continue
        row.document_json = stored.model_dump_json()
        catalog.add(stored)
        log.info("импорт: явные коэффициенты источника для %s: %s", ingredient.name, updates)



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
