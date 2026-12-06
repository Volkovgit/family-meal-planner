"""Файловое хранилище сборщика: атомарная запись, index.json, resume."""
from __future__ import annotations

import json
from pathlib import Path

import pytest

from tools.vkusvill.models import ScrapedRecipe, SectionRef
from tools.vkusvill.storage import (
    assert_same_section,
    has_recipe,
    load_index,
    load_recipes,
    rebuild_index,
    save_recipe,
)

SECTION = SectionRef(slug="mnogobelka", title="Много белка",
                     url="https://vkusvill.ru/media/recipes/mnogobelka/")


@pytest.fixture()
def scraped() -> ScrapedRecipe:
    return ScrapedRecipe.model_validate({
        "source_id": "5806502",
        "slug": "stir-fray",
        "url": "https://vkusvill.ru/media/recipes/stir-fray.html",
        "section": SECTION.model_dump(),
        "fetched_at": "2026-12-06T18:00:00+00:00",
        "content_hash": "sha256:abc",
        "title": "Стир-фрай",
        "servings": {"min": "4", "max": "4", "base": "4", "unit_text": "порции",
                     "source_text": "4 порции"},
        "tags": {"site": [], "category": "Азиатская кухня",
                 "collections": [{"name": "Много белка", "url": None}],
                 "breadcrumbs": [], "all": ["Азиатская кухня", "Много белка"]},
        "image": {"source_url": "https://vkusvill.ru/x.jpg", "local_path": "images/stir-fray.jpg"},
        "issues": [],
    })


def _run(cards: int = 1, **extra: object) -> dict[str, object]:
    payload: dict[str, object] = {"mode": "full", "cards_found": cards, "skipped": [], "failed": []}
    payload.update(extra)
    return payload


def test_save_and_rebuild_index(tmp_path: Path, scraped: ScrapedRecipe) -> None:
    save_recipe(tmp_path, scraped)
    assert has_recipe(tmp_path, scraped.slug)
    index = rebuild_index(tmp_path, SECTION, _run())
    assert index["recipes_written"] == 1
    assert index["run"]["cards_found"] == 1  # type: ignore[index]
    stored = load_index(tmp_path)
    assert stored is not None
    entry = stored["recipes"][0]
    assert entry["slug"] == scraped.slug
    assert entry["image_local"] == "images/stir-fray.jpg"
    assert entry["collections"] == ["Много белка"]


def test_index_command_keeps_previous_run(tmp_path: Path, scraped: ScrapedRecipe) -> None:
    save_recipe(tmp_path, scraped)
    rebuild_index(tmp_path, SECTION, _run(cards=5))
    index = rebuild_index(tmp_path, SECTION, {})
    assert index["run"]["cards_found"] == 5  # type: ignore[index]


def test_other_section_refused(tmp_path: Path, scraped: ScrapedRecipe) -> None:
    save_recipe(tmp_path, scraped)
    rebuild_index(tmp_path, SECTION, _run())
    with pytest.raises(ValueError, match="раздел"):
        assert_same_section(tmp_path, SectionRef(slug="deserty", title="Десерты", url="u"))


def test_same_section_allowed(tmp_path: Path, scraped: ScrapedRecipe) -> None:
    save_recipe(tmp_path, scraped)
    rebuild_index(tmp_path, SECTION, _run())
    assert_same_section(tmp_path, SECTION)


def test_index_file_is_valid_json(tmp_path: Path, scraped: ScrapedRecipe) -> None:
    save_recipe(tmp_path, scraped)
    rebuild_index(tmp_path, SECTION, _run())
    payload = json.loads((tmp_path / "index.json").read_text(encoding="utf-8"))
    assert payload["schema_version"] == 1
    assert payload["section"]["slug"] == "mnogobelka"


def test_load_recipes_sorted(tmp_path: Path, scraped: ScrapedRecipe) -> None:
    save_recipe(tmp_path, scraped)
    second = scraped.model_copy(update={"slug": "aaa-first", "source_id": "2"})
    save_recipe(tmp_path, second)
    assert [item.slug for item in load_recipes(tmp_path)] == ["aaa-first", "stir-fray"]


def test_recipe_file_contains_servings_and_issues(tmp_path: Path, scraped: ScrapedRecipe) -> None:
    path = save_recipe(tmp_path, scraped)
    payload = json.loads(path.read_text(encoding="utf-8"))
    assert payload["servings"]["base"] == "4"
    assert payload["issues"] == []


def test_run_counters_are_reported_as_is(tmp_path: Path, scraped: ScrapedRecipe) -> None:
    save_recipe(tmp_path, scraped)
    run = _run(3, cards_planned=3, cards_fetched=2, cards_written=1, resumed=1,
               stopped_by="blocked")
    index = rebuild_index(tmp_path, SECTION, run)
    stored = index["run"]
    assert isinstance(stored, dict)
    assert stored["cards_planned"] == 3
    assert stored["cards_found"] == 3  # синоним для уже записанных index.json
    assert stored["cards_fetched"] == 2
    assert stored["cards_written"] == 1
    assert stored["resumed"] == 1
    assert stored["stopped_by"] == "blocked"


def test_legacy_run_without_new_counters_still_readable(
    tmp_path: Path, scraped: ScrapedRecipe,
) -> None:
    """index.json, записанный до правки, читается как есть: cards_found без новых полей."""
    save_recipe(tmp_path, scraped)
    rebuild_index(tmp_path, SECTION, _run(cards=7))
    stored = load_index(tmp_path)
    assert stored is not None
    run = stored["run"]
    assert isinstance(run, dict)
    assert run["cards_found"] == 7
    assert "cards_planned" not in run
