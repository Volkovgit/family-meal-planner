"""Файловое хранилище сборщика: recipes/<slug>.json, images/, index.json."""
from __future__ import annotations

import json
import os
import tempfile
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from tools.vkusvill.models import ScrapedRecipe, SectionRef


def atomic_write_json(path: Path, payload: dict[str, Any]) -> None:
    """Записать JSON атомарно: временный файл рядом и os.replace."""
    path.parent.mkdir(parents=True, exist_ok=True)
    handle, temp_name = tempfile.mkstemp(dir=path.parent, prefix=path.name, suffix=".tmp")
    try:
        with os.fdopen(handle, "w", encoding="utf-8", newline="\n") as stream:
            json.dump(payload, stream, ensure_ascii=False, indent=2)
            stream.write("\n")
        os.replace(temp_name, path)
    except Exception:
        Path(temp_name).unlink(missing_ok=True)
        raise


def recipe_path(out_dir: Path, slug: str) -> Path:
    return out_dir / "recipes" / f"{slug}.json"


def has_recipe(out_dir: Path, slug: str) -> bool:
    return recipe_path(out_dir, slug).is_file()


def save_recipe(out_dir: Path, recipe: ScrapedRecipe) -> Path:
    path = recipe_path(out_dir, recipe.slug)
    atomic_write_json(path, recipe.model_dump(mode="json"))
    return path


def load_recipe(path: Path) -> ScrapedRecipe:
    return ScrapedRecipe.model_validate_json(path.read_text(encoding="utf-8"))


def load_recipes(out_dir: Path) -> list[ScrapedRecipe]:
    folder = out_dir / "recipes"
    if not folder.is_dir():
        return []
    recipes = [load_recipe(path) for path in sorted(folder.glob("*.json"))]
    recipes.sort(key=lambda item: item.slug)
    return recipes


def load_index(out_dir: Path) -> dict[str, Any] | None:
    path = out_dir / "index.json"
    if not path.is_file():
        return None
    payload = json.loads(path.read_text(encoding="utf-8"))
    return payload if isinstance(payload, dict) else None


def assert_same_section(out_dir: Path, section: SectionRef) -> None:
    """Один каталог вывода — один раздел: чужой индекс не перетираем молча."""
    index = load_index(out_dir)
    if index is None:
        return
    stored = index.get("section")
    stored_slug = stored.get("slug") if isinstance(stored, dict) else None
    if stored_slug and stored_slug != section.slug:
        raise ValueError(
            f"в {out_dir} уже собран раздел {stored_slug!r}; "
            f"для {section.slug!r} используйте отдельный --out"
        )


def _entry(recipe: ScrapedRecipe) -> dict[str, Any]:
    image_local = recipe.image.local_path if recipe.image is not None else None
    return {
        "slug": recipe.slug,
        "source_id": recipe.source_id,
        "title": recipe.title,
        "url": recipe.url,
        "category": recipe.tags.category,
        "collections": [tag.name for tag in recipe.tags.collections],
        "servings_base": recipe.servings.base,
        "servings_max": recipe.servings.max,
        "file": f"recipes/{recipe.slug}.json",
        "image_local": image_local,
        "issues": len(recipe.issues),
    }


def _normalize_run(run: dict[str, Any]) -> dict[str, Any]:
    """Счётчики прогона: `cards_found` — синоним `cards_planned`.

    Новый scrape пишет оба поля, чтобы старые читатели `cards_found` не
    сломались. Уже записанный index.json без `cards_planned` читается как есть:
    недостающие ключи не додумываются.
    """
    normalized = dict(run)
    if "cards_planned" in normalized:
        normalized["cards_found"] = normalized["cards_planned"]
    return normalized


def rebuild_index(
    out_dir: Path, section: SectionRef, run: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Пересобрать index.json из файлов; run={} сохраняет прежний отчёт запуска."""
    previous = load_index(out_dir) or {}
    recipes = load_recipes(out_dir)
    if run:
        run_payload: dict[str, Any] = _normalize_run(run)
        run_payload.setdefault("started_at", datetime.now(UTC).isoformat())
    else:
        stored_run = previous.get("run")
        run_payload = _normalize_run(stored_run) if isinstance(stored_run, dict) else {}

    index: dict[str, Any] = {
        "schema_version": 1,
        "source": "vkusvill",
        "section": {"slug": section.slug, "title": section.title, "url": section.url},
        "generated_at": datetime.now(UTC).isoformat(),
        "run": run_payload,
        "recipes_written": len(recipes),
        "recipes": [_entry(recipe) for recipe in recipes],
    }
    atomic_write_json(out_dir / "index.json", index)
    return index
