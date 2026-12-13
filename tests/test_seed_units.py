"""Согласованность единиц и справочных коэффициентов в seed-пакетах."""
from __future__ import annotations

import json
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parents[1]
BUNDLES = sorted((ROOT / "data" / "seed").glob("initial_*.json"))

# id в таблице ingredients -> (имя, id в seed-пакетах, плотность, масса штуки).
# Канонические id 39+ присвоены при импорте, в исходных пакетах у этих
# ингредиентов собственные стабильные id.
TARGETS: dict[int, tuple[str, tuple[int, ...], float, int | None]] = {
    4: ("Мука", (4,), 0.53, None),
    5: ("Куриное филе", (5,), 1.05, 174),
    7: ("Картофель", (7,), 0.65, 170),
    8: ("Морковь", (8,), 0.51, 61),
    9: ("Лук репчатый", (9,), 0.68, 110),
    14: ("Соль", (14,), 1.2, None),
    17: ("Капуста", (17,), 0.38, 900),
    39: ("Сыр чеддер тёртый", (81016,), 0.48, None),
    40: ("Помидор", (81017,), 0.75, 123),
    44: ("Лук зелёный", (81021, 91047), 0.42, 15),
    46: ("Перец сладкий", (81023, 91033), 0.63, 119),
    64: ("Сыр моцарелла", (81042, 91041), 0.48, None),
    66: ("Сельдерей стеблевой", (81044, 91025), 0.6, 40),
    117: ("Томаты консервированные кусочками с соком", (91011,), 1.0, None),
    125: ("Сыр чеддер", (91024,), 0.48, None),
    126: ("Бульон с пониженным содержанием соли", (91026,), 1.0, None),
    145: ("Бульон куриный с пониженным содержанием соли", (91050,), 1.0, None),
    152: ("Сыр тёртый", (91057,), 0.48, None),
    156: ("Сыр пармезан", (91061,), 0.42, None),
    164: ("Пюре тыквенное консервированное без добавок", (91069,), 1.0, None),
    183: ("Шампиньоны свежие", (91091,), 0.35, None),
    191: ("Бульон куриный обезжиренный", (91099,), 1.0, None),
}


def _load(path: Path) -> dict[str, Any]:
    bundle: dict[str, Any] = json.loads(path.read_text(encoding="utf-8"))
    return bundle


def _ingredients(bundle: dict[str, Any]) -> list[dict[str, Any]]:
    items: list[dict[str, Any]] = bundle["ingredients"]
    return items


def _can_convert(source: str, target: str, ingredient: dict[str, Any]) -> bool:
    if source == target:
        return True
    pair = {source, target}
    density = ingredient.get("density_g_per_ml")
    grams = ingredient.get("grams_per_piece")
    if pair == {"g", "ml"}:
        return density is not None
    if pair == {"g", "pcs"}:
        return grams is not None
    if pair == {"ml", "pcs"}:
        return density is not None and grams is not None
    return False


def test_all_recipe_ingredients_convert_to_catalog_unit() -> None:
    for path in BUNDLES:
        bundle = _load(path)
        by_id = {item["id"]: item for item in _ingredients(bundle)}
        for recipe in bundle["recipes"]:
            for row in recipe["ingredients"]:
                ingredient = by_id[row["ingredient_id"]]
                assert _can_convert(row["unit"], ingredient["unit"], ingredient), (
                    f"{path.name}: {recipe['title_ru']} — {ingredient['name']}: "
                    f"нельзя пересчитать {row['unit']} → {ingredient['unit']}"
                )


def test_reference_conversion_coefficients_are_exact_and_positive() -> None:
    occurrences = [
        item for path in BUNDLES for item in _ingredients(_load(path))
    ]
    found: set[int] = set()
    for canonical_id, (name, seed_ids, density, grams) in TARGETS.items():
        for seed_id in seed_ids:
            matches = [item for item in occurrences if item["id"] == seed_id]
            assert matches, f"id {canonical_id} ({name}) не найден в seed-пакетах: {seed_id}"
            for ingredient in matches:
                assert ingredient["name"] == name
                assert ingredient["density_g_per_ml"] == density
                assert ingredient["grams_per_piece"] == grams
                assert ingredient["density_g_per_ml"] > 0
                if grams is not None:
                    assert ingredient["grams_per_piece"] > 0
                assert "Коэффициенты пересчёта" in ingredient["source_notes"]
        found.add(canonical_id)
    assert found == set(TARGETS)
    assert len(found) == 22
