"""Экспорт/импорт RawRecipe в JSONL и пакетный parse каталога артефактов.

Сбой одной карточки не роняет остальные: ошибка попадает в отчёт.
Дубликаты source_id удаляются (первая карточка побеждает).
"""
from __future__ import annotations

import json
from collections.abc import Iterable, Iterator
from pathlib import Path

from app.ingestion.manifest import load_manifest
from app.log import get_logger
from app.services.contracts import RawRecipe, SourceArtifact
from app.services.interfaces import RecipeParser

log = get_logger(__name__)


def export_jsonl(raw_recipes: Iterable[RawRecipe], out_path: Path) -> Path:
    """Пишет RawRecipe по одному JSON на строку; возвращает путь файла."""
    out_path = Path(out_path)
    out_path.parent.mkdir(parents=True, exist_ok=True)
    count = 0
    with out_path.open("w", encoding="utf-8") as fh:
        for recipe in raw_recipes:
            fh.write(json.dumps(recipe.model_dump(mode="json"), ensure_ascii=False) + "\n")
            count += 1
    log.info("exported %d raw recipes -> %s", count, out_path)
    return out_path


def iter_jsonl(path: Path) -> Iterator[RawRecipe]:
    """Читает JSONL обратно в RawRecipe; битая строка — ValueError с номером."""
    with Path(path).open(encoding="utf-8") as fh:
        for lineno, line in enumerate(fh, start=1):
            if not line.strip():
                continue
            try:
                yield RawRecipe.model_validate(json.loads(line))
            except (json.JSONDecodeError, ValueError) as exc:
                msg = f"{path}:{lineno}: invalid RawRecipe line: {exc}"
                raise ValueError(msg) from exc


def parse_dir(raw_dir: Path, parser: RecipeParser) -> tuple[list[RawRecipe], list[str]]:
    """Парсит все <source_id>.meta.json в каталоге; ошибки — в отчёт, не исключение.

    Возвращает (recipes, errors); дубликаты source_id пропускаются с записью в отчёт.
    """
    raw_dir = Path(raw_dir)
    recipes: list[RawRecipe] = []
    errors: list[str] = []
    seen: set[str] = set()
    hints_by_manifest: dict[Path, dict[str, str | None]] = {}
    meta_paths = sorted(raw_dir.rglob("*.meta.json"))
    log.info("parse_dir %s: %d artifacts", raw_dir, len(meta_paths))
    for meta_path in meta_paths:
        try:
            artifact = SourceArtifact.model_validate_json(
                meta_path.read_text(encoding="utf-8")
            )
        except (ValueError, OSError) as exc:
            errors.append(f"{meta_path}: bad artifact meta: {exc}")
            log.warning("bad artifact meta %s: %s", meta_path, exc)
            continue
        if artifact.source_id in seen:
            errors.append(f"{meta_path}: duplicate source_id {artifact.source_id!r}, skipped")
            continue
        try:
            manifest_path = meta_path.parent / "manifest.yaml"
            if manifest_path not in hints_by_manifest:
                hints_by_manifest[manifest_path] = {
                    entry.source_id: entry.meal_hint
                    for entry in load_manifest(manifest_path)
                } if manifest_path.exists() else {}
            hints = hints_by_manifest[manifest_path]
            recipe = parser.parse(artifact)
            hint = hints.get(artifact.source_id)
            if hint and hint not in recipe.metadata_raw.meal_hints:
                recipe.metadata_raw.meal_hints.append(hint)
        except Exception as exc:  # сбой одной карточки не роняет остальные
            errors.append(f"{meta_path}: parse failed: {exc}")
            log.warning("parse failed %s: %s", meta_path, exc)
            continue
        seen.add(artifact.source_id)
        recipes.append(recipe)
    return recipes, errors
