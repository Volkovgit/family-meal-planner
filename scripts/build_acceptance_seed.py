"""Собрать офлайн-бандл рецептов из локального каталога для приёмки.

Читает `Recipe`-документы из копии рабочей БД (`data/e2e.db` по умолчанию),
дополняет карточки понятным описанием и тегами (приём пищи + способ
приготовления) и печатает JSON-бандл формата `mp recipes import-bundle --file`.

Фото не скачивается: в этой среде нет сети. `image.source_url` остаётся пустым,
интерфейс обязан корректно показывать карточку без фото.

Запуск:
    uv run python scripts/build_acceptance_seed.py --database data/e2e.db
"""
from __future__ import annotations

import argparse
import json
import sqlite3
from pathlib import Path

DEPARTMENTS = {
    "zavtrak": "Завтрак",
    "obed": "Обед",
    "uzhin": "Ужин",
}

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
    for (document_json,) in rows:
        document = json.loads(document_json)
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


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--database", type=Path, default=Path("data/e2e.db"))
    parser.add_argument("--out", type=Path, default=Path("data/seed/acceptance-bundle.json"))
    args = parser.parse_args()
    payload = bundle(args.database)
    args.out.parent.mkdir(parents=True, exist_ok=True)
    args.out.write_text(json.dumps(payload, ensure_ascii=False, indent=1), encoding="utf-8")
    print(f"рецептов: {len(payload['recipes'])}, ингредиентов: {len(payload['ingredients'])} -> {args.out}")


if __name__ == "__main__":
    main()
