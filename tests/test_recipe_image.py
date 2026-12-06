"""Фото рецепта в контракте: опциональное поле, читает старые JSON."""
from __future__ import annotations

import json
from decimal import Decimal
from pathlib import Path
from typing import Any

from app.services.contracts import Recipe, RecipeImage, SourceRef


def _base(**kw: Any) -> dict[str, Any]:
    payload: dict[str, Any] = {
        "id": 1,
        "revision": 1,
        "status": "approved",
        "title_ru": "Каша овсяная",
        "source": SourceRef(name="manual", source_id="m1").model_dump(),
        "ingredients": [],
        "steps": ["Смешайте"],
        "base_servings": Decimal("2"),
        "portion_weight_g": Decimal("250"),
        "nutrition": {"per_portion": {"kcal": Decimal("300")}, "precision": "manual"},
        "metadata": {"primary_meal": "zavtrak", "meal_types": ["zavtrak"]},
    }
    payload.update(kw)
    return payload


def test_legacy_json_without_image_is_accepted() -> None:
    recipe = Recipe.model_validate(_base())
    assert recipe.image is None


def test_legacy_seed_catalog_reads() -> None:
    payload = json.loads(
        Path("data/seed/real_catalog.documents.json").read_text(encoding="utf-8")
    )
    recipe = Recipe.model_validate(payload["recipes"][0])
    assert recipe.image is None


def test_image_roundtrip_keeps_all_fields() -> None:
    recipe = Recipe.model_validate(_base(image={
        "source_url": "https://vkusvill.ru/x.jpg",
        "local_path": "data/vkusvill/images/x.jpg",
        "alt": "Блюдо",
    }))
    assert recipe.image is not None
    again = Recipe.model_validate_json(recipe.model_dump_json())
    assert again.image == recipe.image


def test_image_rejects_unknown_field() -> None:
    import pytest

    with pytest.raises(ValueError):
        RecipeImage.model_validate({"url": "https://vkusvill.ru/x.jpg"})
