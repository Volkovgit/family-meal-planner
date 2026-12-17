"""Импорт собранных рецептов ВкусВилл в каталог Recipe."""
from __future__ import annotations

import json
from pathlib import Path
from typing import Any

from app.services.recipes.service import CatalogService
from app.services.recipes.vkusvill_import import (
    clean_description,
    import_vkusvill_dir,
    split_issues,
)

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
    description: str = "Быстрая обжарка.",
    issues: list[str] | None = None,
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
        "description": description,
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
        "issues": list(issues or []),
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


def test_unknown_unit_blocks_approval_without_guessing_pieces(session, tmp_path: Path) -> None:
    """«стакан» не повод считать ингредиент штукой: карточка уходит в review."""
    write_recipe_json(tmp_path, ingredients=[("Мука", "1", "стакан"), ("Соль", "2", "г")])
    report = import_vkusvill_dir(session, tmp_path, approve=True)
    assert report["approved"] == 0
    assert report["needs_review"] == 1
    recipe = CatalogService(session).list_recipes()[0]
    assert recipe.status == "needs_review"
    assert any("единица не распознана" in issue for issue in recipe.issues)
    assert "Мука" not in {item.name for item in CatalogService(session).list_ingredients()}


def test_piece_units_are_recognized(session, tmp_path: Path) -> None:
    write_recipe_json(tmp_path, ingredients=[("Ветчина", "4", "кус.")])
    report = import_vkusvill_dir(session, tmp_path, approve=True)
    assert report["approved"] == 1
    recipe = CatalogService(session).list_recipes()[0]
    assert recipe.ingredients[0].unit == "pcs"
    assert not any("единица не распознана" in issue for issue in recipe.issues)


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


def test_image_failure_goes_to_warnings_not_issues(session, tmp_path: Path) -> None:
    """Нет картинки — проблема доставки контента, а не качества рецепта."""
    write_recipe_json(tmp_path, with_image=False, issues=["image_download_failed"])
    report = import_vkusvill_dir(session, tmp_path, approve=True)
    recipe = CatalogService(session).list_recipes()[0]
    assert recipe.issues == []
    assert "image_download_failed" in recipe.import_warnings
    assert report["approved"] == 1
    assert recipe.status == "approved"


def test_servings_range_stays_blocking(session, tmp_path: Path) -> None:
    write_recipe_json(tmp_path, issues=["servings_range: 3–4"])
    report = import_vkusvill_dir(session, tmp_path, approve=True)
    recipe = CatalogService(session).list_recipes()[0]
    assert "servings_range: 3–4" in recipe.issues
    assert "servings_range: 3–4" not in recipe.import_warnings
    assert report["needs_review"] == 1
    assert report["approved"] == 0


def test_both_kinds_are_split(session, tmp_path: Path) -> None:
    write_recipe_json(
        tmp_path,
        ingredients=[("Креветки", "600", "г")],
        issues=["image_download_failed", "ingredients_count_mismatch: 5 ≠ 6"],
    )
    import_vkusvill_dir(session, tmp_path)
    recipe = CatalogService(session).list_recipes()[0]
    assert recipe.issues == ["ingredients_count_mismatch: 5 ≠ 6"]
    assert recipe.import_warnings == ["image_download_failed"]
    blocking, warnings = split_issues(
        ["image_download_failed", "image_thumb_missing", "servings_range: 3–4"]
    )
    assert blocking == ["servings_range: 3–4"]
    assert warnings == ["image_download_failed", "image_thumb_missing"]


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


SERVICE_TAIL = (
    "Итоговое время приготовления 6 порций блюда «ПП–чебуреки» —  40 минут. "
    "Активное время готовки — 15 минут. Калорийность на 100 г около 144.3 kcal."
)


def test_clean_description_only_service_tail_gives_empty() -> None:
    assert clean_description(SERVICE_TAIL) == ""


def test_clean_description_cuts_tail_in_middle() -> None:
    text = (
        "Чебуреки по этому рецепту — лёгкая и хрустящая альтернатива "
        "классической мясной выпечке, где вместо теста используется рисовая бумага.\n"
        "Идеально для тех, кто следит за питанием.\n\n"
        + SERVICE_TAIL
    )
    cleaned = clean_description(text)
    assert cleaned == (
        "Чебуреки по этому рецепту — лёгкая и хрустящая альтернатива "
        "классической мясной выпечке, где вместо теста используется рисовая бумага.\n"
        "Идеально для тех, кто следит за питанием."
    )
    assert "Итоговое время" not in cleaned
    assert "Активное время" not in cleaned
    assert "Калорийность на 100 г" not in cleaned


def test_clean_description_without_markers_returns_text_as_is() -> None:
    text = "Быстрая обжарка креветок в соевом соусе."
    assert clean_description(text) == text


def test_clean_description_empty_stays_empty() -> None:
    assert clean_description("") == ""
    assert clean_description("   \n\n  ") == ""


def test_clean_description_matches_marker_case_insensitively() -> None:
    text = "Простое блюдо.\nКАЛОРИЙНОСТЬ НА 100 Г около 100 kcal."
    assert clean_description(text) == "Простое блюдо."


def test_clean_description_each_marker_starts_tail() -> None:
    body = "Основное описание."
    for marker in (
        "Итоговое время приготовления", "Активное время готовки",
        "Калорийность на 100 г", "Время приготовления",
    ):
        assert clean_description(f"{body}\n{marker} — 20 минут.") == body


def test_clean_description_collapses_blank_lines() -> None:
    text = "Первая строка.\n\n\n\nВторая строка.   "
    assert clean_description(text) == "Первая строка.\n\nВторая строка."


def test_import_strips_service_tail_from_real_example(session, tmp_path: Path) -> None:
    """Содержимое data/vkusvill/recipes/pp-chebureki.json (файлы в .gitignore)."""
    payload: dict[str, Any] = {
        "schema_version": 1,
        "source": "vkusvill",
        "source_id": "5808041",
        "slug": "pp-chebureki",
        "url": "https://vkusvill.ru/media/recipes/pp-chebureki.html",
        "section": {"slug": "mnogobelka", "title": None,
                    "url": "https://vkusvill.ru/media/recipes/mnogobelka/"},
        "fetched_at": "2026-12-06T17:48:27.387616+00:00",
        "content_hash": "sha256:8bc36aa248e36a0bcfd1196241c62edb6294c463f74613c1b1e6e606ceb59428",
        "title": "ПП-чебуреки",
        "description": (
            "Чебуреки по этому рецепту — лёгкая и хрустящая альтернатива классической "
            "мясной выпечке, где вместо теста используется рисовая бумага. Идеально для "
            "тех, кто следит за питанием, но не хочет отказывать себе во вредностях и "
            "жареной еде.\n\n" + SERVICE_TAIL
        ),
        "timing": {"prep_min": 15, "cook_min": 25, "total_min": 40},
        "servings": {"min": "6", "max": "6", "base": "6", "unit_text": "порции",
                     "source_text": "6 порций"},
        "ingredients": [
            {"name": "Рисовая бумага", "quantity_text": "6 лист.", "quantity": "6",
             "unit": "лист."},
            {"name": "Фарш говяжий", "quantity_text": "400 г", "quantity": "400",
             "unit": "г"},
        ],
        "steps": [{"number": 1, "text": "Смочите листы рисовой бумаги в воде."}],
        "nutrition": {"basis": "per_100g", "calories_kcal": "144.3",
                      "protein_g": "14.5", "fat_g": "8.8", "carbs_g": "1.6",
                      "fiber_g": None, "source_text": {}},
        "tags": {"site": [{"name": "Готовим", "url": None}], "category": "Выпечка",
                 "collections": [{"name": "Правильное питание", "url": None}],
                 "breadcrumbs": ["Выпечка"], "all": ["Готовим", "Выпечка"]},
        "image": {"source_url": "https://vkusvill.ru/x.webp", "local_path": None},
        "rating": None,
        "issues": ["image_download_failed"],
    }
    folder = tmp_path / "recipes"
    folder.mkdir(parents=True, exist_ok=True)
    (folder / "pp-chebureki.json").write_text(
        json.dumps(payload, ensure_ascii=False), encoding="utf-8"
    )
    report = import_vkusvill_dir(session, tmp_path)
    assert report["created"] == 1
    recipe = CatalogService(session).list_recipes()[0]
    assert recipe.description.startswith("Чебуреки по этому рецепту")
    assert "Итоговое время" not in recipe.description
    assert "Калорийность на 100 г" not in recipe.description
    assert "Активное время готовки" not in recipe.description
