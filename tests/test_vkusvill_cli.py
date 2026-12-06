"""CLI сборщика: команды, валидация флагов и офлайн-команды."""
from __future__ import annotations

from pathlib import Path

from typer.testing import CliRunner

from tools.vkusvill.cli import app


def test_help_lists_commands() -> None:
    result = CliRunner().invoke(app, ["--help"])
    assert result.exit_code == 0
    for name in ("scrape", "reparse", "index"):
        assert name in result.output


def test_index_on_empty_dir_reports_zero(tmp_path: Path) -> None:
    result = CliRunner().invoke(app, ["index", "--out", str(tmp_path)])
    assert result.exit_code == 0
    assert "0" in result.output
    assert (tmp_path / "index.json").is_file()


def test_index_keeps_existing_section_slug(tmp_path: Path) -> None:
    (tmp_path / "recipes").mkdir()
    CliRunner().invoke(app, ["index", "--out", str(tmp_path)])
    result = CliRunner().invoke(app, ["index", "--out", str(tmp_path),
                                      "--section", "https://vkusvill.ru/media/recipes/deserty/"])
    assert result.exit_code == 0
    payload = (tmp_path / "index.json").read_text(encoding="utf-8")
    assert "mnogobelka" in payload


def test_reparse_without_raw_dir_fails_clearly(tmp_path: Path) -> None:
    result = CliRunner().invoke(app, ["reparse", "--out", str(tmp_path)])
    assert result.exit_code == 1
    assert "raw" in result.output.lower()


def test_scrape_rejects_fast_delay(tmp_path: Path) -> None:
    result = CliRunner().invoke(app, ["scrape", "--out", str(tmp_path), "--delay", "0.5"])
    assert result.exit_code == 1
    assert "2" in result.output


def test_scrape_section_conflict_refused(tmp_path: Path) -> None:
    CliRunner().invoke(app, ["index", "--out", str(tmp_path)])
    result = CliRunner().invoke(app, ["scrape", "--out", str(tmp_path),
                                      "--section", "https://vkusvill.ru/media/recipes/deserty/"])
    assert result.exit_code == 1
    assert "раздел" in result.output


def test_reparse_rewrites_json_from_raw(tmp_path: Path) -> None:
    raw = tmp_path / "raw"
    raw.mkdir()
    (raw / "stir-fray.html").write_text(_minimal_page(), encoding="utf-8")
    result = CliRunner().invoke(app, ["reparse", "--out", str(tmp_path)])
    assert result.exit_code == 0, result.output
    assert (tmp_path / "recipes" / "stir-fray.json").is_file()


def _minimal_page() -> str:
    import json

    recipe = {
        "@context": "https://schema.org",
        "@type": "Recipe",
        "name": "Стир-фрай",
        "recipeYield": "4",
        "recipeIngredient": ["Креветки: 600 г"],
        "recipeInstructions": [{"@type": "HowToStep", "text": "Обжарьте."}],
        "nutrition": {"calories": "113.5 ккал"},
    }
    return (
        "<html><head>"
        f'<script type="application/ld+json">{json.dumps(recipe, ensure_ascii=False)}</script>'
        '</head><body><div data-recipe-id="1"></div></body></html>'
    )
