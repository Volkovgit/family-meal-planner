"""Модели сборщика ВкусВилл: сериализация и отказ от лишних полей."""
from __future__ import annotations

import pytest

from tools.vkusvill.models import ScrapedRecipe


def _recipe(**kw):
    defaults = dict(
        source_id="5806502",
        slug="stir-fray",
        url="https://vkusvill.ru/media/recipes/stir-fray.html",
        section={"slug": "mnogobelka", "title": "Много белка",
                 "url": "https://vkusvill.ru/media/recipes/mnogobelka/"},
        fetched_at="2026-12-06T18:00:00+00:00",
        content_hash="sha256:abc",
        title="Стир-фрай",
        timing={"prep_min": 15, "cook_min": None, "total_min": 15},
        servings={"min": "3", "max": "4", "base": None, "unit_text": "порции",
                  "source_text": "3–4 порции"},
        ingredients=[{"name": "Креветки", "quantity_text": "600 г",
                      "quantity": "600", "unit": "г"}],
        steps=[{"number": 1, "text": "Обжарьте."}],
        nutrition={"basis": "per_100g", "calories_kcal": "113.5", "protein_g": "11.7",
                   "fat_g": "5.6", "carbs_g": "4", "fiber_g": None, "source_text": {}},
        tags={"site": [], "category": "Азиатская кухня", "collections": [],
              "breadcrumbs": ["Азиатская кухня"], "all": ["Азиатская кухня"]},
        image=None,
        rating=None,
        issues=[],
    )
    defaults.update(kw)
    return ScrapedRecipe.model_validate(defaults)


def test_range_servings_has_no_base() -> None:
    recipe = _recipe()
    assert recipe.servings.min == "3"
    assert recipe.servings.max == "4"
    assert recipe.servings.base is None


def test_unknown_nutrition_fields_are_none() -> None:
    recipe = _recipe()
    assert recipe.nutrition.fiber_g is None
    assert recipe.image is None


def test_extra_field_is_rejected() -> None:
    with pytest.raises(ValueError):
        _recipe(unexpected_field=1)


def test_serialization_keeps_decimal_strings() -> None:
    payload = _recipe().model_dump(mode="json")
    assert payload["servings"]["min"] == "3"
    assert payload["nutrition"]["calories_kcal"] == "113.5"
