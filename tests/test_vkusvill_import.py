"""Импорт собранных рецептов ВкусВилл в каталог Recipe."""
from __future__ import annotations

import json
from pathlib import Path
from typing import Any

from app.services.recipes.service import CatalogService
from app.services.recipes.vkusvill_import import import_vkusvill_dir

SECTION = {"slug": "mnogobelka", "title": "Много белка",
           "url": "https://vkusvill.ru/media/recipes/mnogobelka/"}


def write_recipe_json(
    out: Path,
    *,
    slug: str = "stir-fray",
    per_100g: str | None = "113.5",
    ingredients: list[tuple[str, str | None, str]] | None = None,
    servings: dict[str, Any] | None = None,
    steps: list[str] | None = None,
    with_image: bool = True,
    collections: list[dict[str, Any]] | None = None,
) -> Path:
    folder = out / "recipes"
    folder.mkdir(parents=True, exist_ok=True)
    rows = ingredients or [("Креветки", "600", "г"), ("Соль", None, "г")]
    payload: dict[str, Any] = {
        "schema_version": 1,
        "source": "vkusvill",
        "source_id": f"id-{slug}",
        "slug": slug,
        "url": f"https://vkusvill.ru/media/recipes/{slug}.html",
        "section": SECTION,
        "fetched_at": "2026-12-06T18:00:00+00:00",
        "content_hash": f"sha256:{slug}",
        "title": "Стир-фрай с креветками",
        "description": "Быстрая обжарка.",
        "timing": {"prep_min": 15, "cook_min": None, "total_min": 15},
        "servings": servings or {"min": "4", "max": "4", "base": "4",
                                 "unit_text": "порции", "source_text": "4 порции"},
        "ingredients": [
            {"name": name, "quantity_text": f"{qty} {unit}" if qty else "по вкусу",
             "quantity": qty, "unit": unit if qty else None}
            for name, qty, unit in rows
        ],
        "steps": [{"number": i, "text": text}
                  for i, text in enumerate(steps or ["Обжарьте креветки."], start=1)],
        "nutrition": {"basis": "per_100g", "calories_kcal": per_100g,
                      "protein_g": "11.7", "fat_g": "5.6", "carbs_g": "4",
                      "fiber_g": None, "source_text": {}},
        "tags": {"site": [{"name": "Готовим", "url": None}],
                 "category": "Азиатская кухня",
                 "collections": collections or [{"name": "Много белка", "url": None}],
                 "breadcrumbs": ["Азиатская кухня"],
                 "all": ["Готовим", "Азиатская кухня"]},
        "image": ({"source_url": "https://vkusvill.ru/x.jpg",
                   "local_path": f"images/{slug}.jpg"} if with_image else None),
        "rating": None,
        "issues": [],
    }
    path = folder / f"{slug}.json"
    path.write_text(json.dumps(payload, ensure_ascii=False), encoding="utf-8")
    return path


def test_import_creates_recipe_with_estimated_portion(session, tmp_path: Path) -> None:
    write_recipe_json(tmp_path)
    report = import_vkusvill_dir(session, tmp_path)
    assert report["created"] == 1
    assert report["errors"] == []
    recipe = CatalogService(session).list_recipes()[0]
    assert recipe.title_ru == "Стир-фрай с креветками"
    assert recipe.nutrition.per_portion is not None
    assert recipe.nutrition.precision == "estimated"
    assert recipe.image is not None
    assert recipe.image.local_path == "images/stir-fray.jpg"
    assert recipe.nutrition.source_notes is not None
    assert "КБЖУ на порцию оценены" in recipe.nutrition.source_notes


def test_estimate_uses_gram_sum_and_servings(session, tmp_path: Path) -> None:
    """600 г ингредиентов, 4 порции, 113.5 ккал/100 г -> 170.25 ккал на порцию."""
    write_recipe_json(tmp_path, ingredients=[("Креветки", "600", "г")],
                      per_100g="113.5")
    import_vkusvill_dir(session, tmp_path)
    recipe = CatalogService(session).list_recipes()[0]
    assert recipe.nutrition.per_portion is not None
    assert recipe.nutrition.per_portion.kcal == 170.25


def test_import_range_servings_uses_min(session, tmp_path: Path) -> None:
    write_recipe_json(tmp_path, servings={"min": "3", "max": "4", "base": None,
                                          "unit_text": "порции", "source_text": "3–4"})
    import_vkusvill_dir(session, tmp_path)
    recipe = CatalogService(session).list_recipes()[0]
    assert recipe.base_servings == 3
    assert "3–4" in " ".join(recipe.issues)


def test_second_import_same_hash_is_noop(session, tmp_path: Path) -> None:
    write_recipe_json(tmp_path)
    import_vkusvill_dir(session, tmp_path)
    report = import_vkusvill_dir(session, tmp_path)
    assert report["noop"] == 1
    assert report["created"] == 0
    assert len(CatalogService(session).list_recipes()) == 1


def test_unknown_ingredient_created_with_other_department(session, tmp_path: Path) -> None:
    write_recipe_json(tmp_path, ingredients=[("Страусиное яйцо", "1", "шт")])
    import_vkusvill_dir(session, tmp_path)
    names = {item.name: item for item in CatalogService(session).list_ingredients()}
    assert names["Страусиное яйцо"].department == "прочее"


def test_to_taste_ingredient_reported_not_lost(session, tmp_path: Path) -> None:
    write_recipe_json(tmp_path, ingredients=[("Соль", None, "г")])
    import_vkusvill_dir(session, tmp_path)
    recipe = CatalogService(session).list_recipes()[0]
    assert "Соль" in " ".join(recipe.import_warnings)
    assert recipe.issues == []


def test_approve_flag_approves_complete_recipe(session, tmp_path: Path) -> None:
    write_recipe_json(tmp_path)
    report = import_vkusvill_dir(session, tmp_path, approve=True)
    assert report["approved"] == 1
    assert CatalogService(session).list_recipes()[0].status == "approved"


def test_no_grams_leaves_recipe_needs_review(session, tmp_path: Path) -> None:
    write_recipe_json(tmp_path, ingredients=[("Соль", None, "г")], per_100g=None)
    report = import_vkusvill_dir(session, tmp_path, approve=True)
    assert report["needs_review"] == 1
    assert report["approved"] == 0


def test_meal_types_only_from_explicit_collections(session, tmp_path: Path) -> None:
    write_recipe_json(tmp_path, collections=[
        {"name": "На завтрак", "url": None}, {"name": "Много белка", "url": None},
    ])
    import_vkusvill_dir(session, tmp_path)
    recipe = CatalogService(session).list_recipes()[0]
    assert recipe.metadata.meal_types == ["zavtrak"]
    assert recipe.metadata.primary_meal == "zavtrak"


def test_no_meal_collections_leaves_meal_types_empty(session, tmp_path: Path) -> None:
    write_recipe_json(tmp_path)
    import_vkusvill_dir(session, tmp_path)
    recipe = CatalogService(session).list_recipes()[0]
    assert recipe.metadata.meal_types == []
    assert recipe.metadata.primary_meal is None


def test_broken_file_does_not_stop_import(session, tmp_path: Path) -> None:
    write_recipe_json(tmp_path, slug="good")
    (tmp_path / "recipes" / "broken.json").write_text("{не json", encoding="utf-8")
    report = import_vkusvill_dir(session, tmp_path)
    assert report["created"] == 1
    assert len(report["errors"]) == 1  # type: ignore[arg-type]
