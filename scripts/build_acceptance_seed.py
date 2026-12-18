"""Собрать офлайн-бандл рецептов из локального каталога для приёмки.

Читает `Recipe`-документы из копии рабочей БД (`data/e2e.db` по умолчанию),
дополняет карточки понятным описанием и тегами (приём пищи + способ
приготовления) и печатает JSON-бандл формата `mp recipes import-bundle --file`.

Фото не скачивается: в этой среде нет сети. `image.source_url` остаётся пустым,
интерфейс обязан корректно показывать карточку без фото.

Подставные коэффициенты (`density_g_per_ml=1`, `grams_per_piece=100`) не выдаются
за проверенные данные: в `source_notes` добавляется явная пометка `synthetic`
(04 §2, 02 §1). «Вода водопроводная» получает `purchase_policy.kind="not_purchased"`
с причиной «вода из крана».

Запуск:
    uv run python scripts/build_acceptance_seed.py --database data/e2e.db
"""
from __future__ import annotations

import argparse
import json
import sqlite3
from decimal import Decimal, InvalidOperation
from pathlib import Path
from typing import Any

from app.services.recipes.importer import normalize_ingredient_name, normalize_recipe_steps

DEPARTMENTS = {
    "zavtrak": "Завтрак",
    "obed": "Обед",
    "uzhin": "Ужин",
}

WATER_NAME = "вода водопроводная"
WATER_REASON = "вода из крана"
SYNTHETIC_DENSITY = Decimal("1")
SYNTHETIC_GRAMS_PER_PIECE = Decimal("100")
SYNTHETIC_NOTE = (
    "Плотность и масса штуки — синтетические коэффициенты импорта (synthetic), "
    "источник их не сообщал."
)
_SYNTHETIC_MARKERS = ("synthetic", "синтетическ")


def _to_decimal(value: object) -> Decimal | None:
    if value is None:
        return None
    try:
        return Decimal(str(value))
    except (InvalidOperation, ValueError):
        return None


def is_marked_synthetic(source_notes: object) -> bool:
    """Пометка synthetic/синтетический в source_notes разрешает подставные коэффициенты."""
    text = str(source_notes or "").casefold()
    return any(marker in text for marker in _SYNTHETIC_MARKERS)


def synthetic_coefficients(ingredient: dict[str, Any]) -> list[str]:
    """Какие коэффициенты выглядят подставными (1/100) без пометки synthetic."""
    if is_marked_synthetic(ingredient.get("source_notes")):
        return []
    found: list[str] = []
    if _to_decimal(ingredient.get("density_g_per_ml")) == SYNTHETIC_DENSITY:
        found.append("density_g_per_ml=1")
    if _to_decimal(ingredient.get("grams_per_piece")) == SYNTHETIC_GRAMS_PER_PIECE:
        found.append("grams_per_piece=100")
    return found


def _normalize_ingredient_name(document: dict[str, Any]) -> dict[str, Any]:
    """Неметрическая мера в названии продукта получает перевод рядом (P2-11).

    «Фасоль … (банка 15 oz)» → «Фасоль … (банка 15 oz ≈ 425 г)». Исходное имя
    сохраняется в `aliases`, чтобы повторный импорт в старую БД не плодил дубли.
    """
    name = str(document.get("name") or "")
    translated = normalize_ingredient_name(name)
    if translated == name:
        return document
    aliases = list(document.get("aliases") or [])
    if name and name not in aliases:
        aliases.append(name)
    return {**document, "name": translated, "aliases": aliases}


def normalize_ingredient_document(document: dict[str, Any]) -> dict[str, Any]:
    """Честная карточка ингредиента: коэффициенты 1/100 помечаются synthetic, вода — not_purchased.

    Плюс понятное название без неметрической меры «без перевода» (P2-11).
    Возвращает новый словарь; исходный документ не изменяется.
    """
    normalized = dict(document)
    if synthetic_coefficients(normalized):
        notes = str(normalized.get("source_notes") or "").strip()
        normalized["source_notes"] = f"{notes} {SYNTHETIC_NOTE}".strip() if notes else SYNTHETIC_NOTE
    if str(normalized.get("name") or "").strip().casefold() == WATER_NAME:
        policy = normalized.get("purchase_policy")
        policy_dict = policy if isinstance(policy, dict) else {}
        if policy_dict.get("kind") != "not_purchased":
            normalized["purchase_policy"] = {"kind": "not_purchased", "reason": WATER_REASON}
        elif not policy_dict.get("reason"):
            normalized["purchase_policy"] = {**policy_dict, "reason": WATER_REASON}
    return _normalize_ingredient_name(normalized)

METHOD_BY_TITLE = (
    ("запек", "запечённые"),
    ("запеч", "запечённые"),
    ("туш", "тушёные"),
    ("жар", "жарка"),
    ("суп", "суп"),
    ("борщ", "суп"),
    ("салат", "салат"),
    ("каш", "варка"),
    ("пюре", "варка"),
    ("омлет", "жарка"),
    ("блин", "выпечка"),
    ("сырник", "жарка"),
    ("запеканк", "выпечка"),
)


def method_tag(title: str) -> str:
    lowered = title.casefold()
    for stem, tag in METHOD_BY_TITLE:
        if stem in lowered:
            return tag
    return "варка"


def describe(title: str, meals: list[str]) -> str:
    times = ", ".join(DEPARTMENTS.get(meal, meal).casefold() for meal in meals)
    return (
        f"Домашнее блюдо «{title}» подходит на {times}. "
        "Количество продуктов указано для базового рецепта и пересчитывается под вашу семью."
    )


def bundle(database: Path) -> dict[str, object]:
    connection = sqlite3.connect(database)
    try:
        rows = connection.execute(
            "select document_json from recipes where status = 'approved' order by id"
        ).fetchall()
        ingredients = [
            json.loads(document_json)
            for (document_json,) in connection.execute(
                "select document_json from ingredients order by id"
            )
        ]
        tools = [
            json.loads(document_json)
            for (document_json,) in connection.execute("select document_json from tools order by id")
        ]
    finally:
        connection.close()
    recipes: list[dict[str, object]] = []
    for ingredient in ingredients:
        if not str(ingredient.get("name") or "").strip():
            ingredient["name"] = f"Продукт #{ingredient['id']}"
    ingredients = [normalize_ingredient_document(ingredient) for ingredient in ingredients]
    for (document_json,) in rows:
        document = json.loads(document_json)
        if isinstance(document.get("steps"), list):
            document["steps"] = normalize_recipe_steps(
                [str(step) for step in document["steps"]]
            )
        metadata = document.setdefault("metadata", {})
        meals = list(metadata.get("meal_types") or [])
        title = str(document.get("title_ru") or "").strip()
        if not document.get("description"):
            document["description"] = describe(title, meals)
        tags = [DEPARTMENTS[meal] for meal in meals if meal in DEPARTMENTS]
        tags.append(method_tag(title))
        stored_tags = metadata.get("tags") or []
        metadata["tags"] = list(dict.fromkeys([*stored_tags, *tags]))
        recipes.append(document)
    return {
        "schema_version": 1,
        "ingredients": ingredients,
        "tools": tools,
        "recipes": recipes,
    }


def invalid_step_units(steps: list[str]) -> list[str]:
    """Неметрические меры и редакторские ремарки в шагах, которых не должно быть в UI (P2-11)."""
    problems: list[str] = []
    for step in steps:
        if "°F" in step:
            problems.append(f"°F без перевода в шаге: {step}")
        if "кварт" in step.casefold():
            problems.append(f"кварты без перевода в шаге: {step}")
        if "редакторски" in step.casefold():
            problems.append(f"редакторская ремарка в шаге: {step}")
        if "ориентир источника для электрической сковороды" in step.casefold():
            problems.append(f"служебный ориентир сковороды в шаге: {step}")
    return problems


def validate_bundle(payload: dict[str, object]) -> list[str]:
    """Проверка честности коэффициентов и контента в готовом бандле (P1-01, P2-11).

    Возвращает список проблем: подставные density=1 / grams_per_piece=100 без
    пометки synthetic; вода не должна иметь purchase_policy.kind="buy";
    у рецептов должно быть описание, а шаги — без °F/«кварт»/редакторских ремарок.
    """
    problems: list[str] = []
    ingredients = payload.get("ingredients")
    if not isinstance(ingredients, list):
        return ["в бандле отсутствует список ingredients"]
    for ingredient in ingredients:
        if not isinstance(ingredient, dict):
            continue
        name = str(ingredient.get("name") or ingredient.get("id"))
        synthetic = synthetic_coefficients(ingredient)
        if synthetic:
            problems.append(
                f"{name}: подставные коэффициенты без пометки synthetic: " + ", ".join(synthetic)
            )
        if (
            str(ingredient.get("name") or "").strip().casefold() == WATER_NAME
            and isinstance(ingredient.get("purchase_policy"), dict)
            and ingredient["purchase_policy"].get("kind") != "not_purchased"
        ):
            problems.append(f"{name}: вода должна быть not_purchased с причиной «{WATER_REASON}»")
    recipes = payload.get("recipes")
    if isinstance(recipes, list):
        for recipe in recipes:
            if not isinstance(recipe, dict):
                continue
            title = str(recipe.get("title_ru") or recipe.get("id"))
            if not str(recipe.get("description") or "").strip():
                problems.append(f"{title}: нет описания рецепта")
            problems.extend(
                f"{title}: {problem}"
                for problem in invalid_step_units([str(step) for step in recipe.get("steps") or []])
            )
    return problems


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--database", type=Path, default=Path("data/e2e.db"))
    parser.add_argument("--out", type=Path, default=Path("data/seed/acceptance-bundle.json"))
    args = parser.parse_args()
    payload = bundle(args.database)
    problems = validate_bundle(payload)
    if problems:
        for problem in problems:
            print(f"ОШИБКА: {problem}")
        raise SystemExit(1)
    args.out.parent.mkdir(parents=True, exist_ok=True)
    args.out.write_text(json.dumps(payload, ensure_ascii=False, indent=1), encoding="utf-8")
    recipes = payload["recipes"]
    ingredients = payload["ingredients"]
    count_recipes = len(recipes) if isinstance(recipes, list) else 0
    count_ingredients = len(ingredients) if isinstance(ingredients, list) else 0
    print(f"рецептов: {count_recipes}, ингредиентов: {count_ingredients} -> {args.out}")


if __name__ == "__main__":
    main()
