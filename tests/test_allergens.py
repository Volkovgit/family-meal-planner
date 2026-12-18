"""Нормализация аллергенов: русские синонимы → коды каталога (P0-01)."""
from __future__ import annotations

import pytest

from app.services.allergens import (
    allowed_allergen_codes,
    label,
    normalize_allergen,
    normalize_allergens,
    unresolved_allergens,
)


@pytest.mark.parametrize(
    ("value", "code"),
    [
        ("молоко", "milk"),
        ("Молоко", "milk"),
        ("  молоко  ", "milk"),
        ("лактоза", "milk"),
        ("непереносимость лактозы", "milk"),
        ("аллергия на молоко", "milk"),
        ("dairy", "milk"),
        ("яйца", "eggs"),
        ("яйцо", "eggs"),
        ("egg", "eggs"),
        ("рыба", "fish"),
        ("морепродукты", "fish"),
        ("орехи", "tree_nuts"),
        ("грецкие орехи", "tree_nuts"),
        ("миндаль", "tree_nuts"),
        ("арахис", "peanut"),
        ("земляной орех", "peanut"),
        ("глютен", "gluten"),
        ("клейковина", "gluten"),
        ("пшеница", "wheat"),
        ("пшеничная мука", "wheat"),
        ("соя", "soy"),
        ("кунжут", "sesame"),
        ("сезам", "sesame"),
        ("горчица", "mustard"),
        ("milk", "milk"),
        ("tree_nuts", "tree_nuts"),
        ("MILK", "milk"),
    ],
)
def test_normalize_allergen_maps_synonyms_to_codes(value: str, code: str) -> None:
    assert normalize_allergen(value) == code


@pytest.mark.parametrize("value", ["киви", "манго", "", "   ", "неизвестный аллерген"])
def test_normalize_allergen_returns_none_for_unknown(value: str) -> None:
    assert normalize_allergen(value) is None


def test_normalize_allergens_deduplicates_and_keeps_order() -> None:
    assert normalize_allergens(["орехи", "молоко", "лактоза", "tree_nuts"]) == [
        "tree_nuts", "milk",
    ]


def test_normalize_allergens_keeps_unknown_value_instead_of_dropping() -> None:
    """Неизвестный аллерген не отбрасывается молча — остаётся строкой."""
    assert normalize_allergens(["киви", "молоко", "", "  "]) == ["киви", "milk"]


def test_unresolved_allergens_lists_only_unknown() -> None:
    assert unresolved_allergens(["киви", "молоко", "манго", "лактоза"]) == ["киви", "манго"]
    assert unresolved_allergens(["milk", "tree_nuts"]) == []


def test_allowed_allergen_codes_are_sorted_contract_codes() -> None:
    codes = allowed_allergen_codes()
    assert codes == [
        "milk", "eggs", "fish", "tree_nuts", "peanut", "gluten", "wheat", "soy", "sesame", "mustard",
    ]
    # Возвращается копия: внешняя правка не меняет справочник.
    codes.append("kiwi")
    assert "kiwi" not in allowed_allergen_codes()


def test_label_returns_russian_name_and_keeps_unknown_code() -> None:
    assert label("milk") == "молоко"
    assert label("tree_nuts") == "орехи"
    assert label("киви") == "киви"
