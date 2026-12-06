"""Синтетический HTML: готовая масса не подменяется суммой сырых продуктов."""
from __future__ import annotations

import hashlib
from datetime import UTC, datetime
from decimal import Decimal
from pathlib import Path

import pytest
from sqlalchemy.orm import Session

from app.commands.ingest import _make_parser
from app.ingestion.sources.medlineplus import MedlinePlusParser
from app.services.contracts import IngredientRaw, SourceArtifact, Unit
from app.services.recipes.importer import import_raw_recipe
from app.services.recipes.service import CatalogService
from tests.factories import make_ingredient


def artifact(tmp_path: Path, *, serving: str = "1 cup (189g)", protein: str = "8g",
             total: str = "45 minutes") -> SourceArtifact:
    path = tmp_path / "synthetic.html"
    path.write_text(f'''<html><h1>Synthetic baked oats</h1>
<div class="recipe-info">Total time: {total} Number of Servings: 6</div>
<div class="mp-content"><h3>Ingredients</h3><ul>
<li>1 1/2 cups rolled oats</li><li>1/4 teaspoon salt (optional)</li></ul></div>
<div class="mp-content"><h3>Directions</h3><ol><li>Mix ingredients.</li>
<li>Bake at 180 °C for 30 minutes.</li></ol><h3>Notes</h3><ul><li>Not a step.</li></ul></div>
<div class="mp-nutrition"><div class="facts-serving-size">Serving size {serving}</div>
Calories 280 Total Fat 7g Total Carbohydrate 41g Protein {protein}</div></html>''', encoding="utf-8")
    return SourceArtifact(
        source="medlineplus", source_id="synthetic", url="https://medlineplus.gov/recipes/synthetic/",
        fetched_at=datetime.now(UTC), content_hash=hashlib.sha256(path.read_bytes()).hexdigest(),
        parser_version="1", local_path=str(path),
    )


def test_legacy_html_retains_metric_nutrients_and_original_instructions(tmp_path: Path) -> None:
    raw = _make_parser("medlineplus").parse(artifact(tmp_path))
    assert raw.nutrition_raw[0].reference_mass_g == Decimal(189)
    assert raw.nutrition_raw[0].values.kcal == Decimal(280)
    assert raw.nutrition_raw[0].values.protein_g == Decimal(8)
    assert raw.nutrition_raw[0].basis == "per_portion"
    assert raw.ingredients_raw[0].quantity_text == "1 1/2"
    assert raw.ingredients_raw[0].unit_text == "cups"
    assert raw.ingredients_raw[1].optional
    assert raw.steps_raw == ["Mix ingredients.", "Bake at 180 °C for 30 minutes."]
    assert raw.tools_raw.names is None and raw.metadata_raw.active_min_raw is None


def test_source_serving_mass_reaches_imported_recipe_without_approval(
    tmp_path: Path, session: Session,
) -> None:
    source = MedlinePlusParser().parse(artifact(tmp_path))
    ingredient = CatalogService(session).add_ingredient(make_ingredient(id=0))

    def resolve(raw: IngredientRaw) -> tuple[int, Unit, Decimal] | None:
        return (ingredient.id, "g", Decimal(100)) if raw.name == "rolled oats" else None

    recipe = import_raw_recipe(session, source, resolve)
    assert recipe.status == "needs_review"
    assert recipe.portion_weight_g == Decimal(189)
    assert recipe.nutrition.per_portion is not None and recipe.nutrition.per_100g is not None
    assert recipe.nutrition.per_portion.kcal == Decimal(280)
    assert abs(recipe.nutrition.per_100g.kcal * Decimal("1.89") - Decimal(280)) < Decimal("0.00001")


def test_missing_weight_stays_unknown(tmp_path: Path) -> None:
    raw = MedlinePlusParser().parse(artifact(tmp_path, serving="1 cup"))
    assert raw.nutrition_raw[0].reference_mass_g is None
    assert raw.portion_weight_g_raw is None and raw.cooked_yield_g_raw is None
    assert "no_cooked_portion_mass" not in raw.issues


def test_missing_protein_is_not_zero(tmp_path: Path) -> None:
    raw = MedlinePlusParser().parse(artifact(tmp_path, protein="unavailable"))
    assert raw.nutrition_raw[0].values.kcal == Decimal(280)
    assert raw.nutrition_raw[0].values.protein_g is None
    assert "nutrition_incomplete" not in raw.issues


@pytest.mark.parametrize(("text", "minutes"), [("1 hour 30 minutes", "90"), ("6 to 12 hours", "720")])
def test_published_total_time_upper_endpoint(tmp_path: Path, text: str, minutes: str) -> None:
    raw = MedlinePlusParser().parse(artifact(tmp_path, total=text))
    assert raw.metadata_raw.total_min_raw == minutes
    assert raw.metadata_raw.active_min_raw is None


@pytest.mark.parametrize(("status", "text"), [
    (403, ""), (429, ""), (200, "User-agent: *\nDisallow: /recipes/\n"),
])
def test_live_probe_never_requests_disallowed_recipe(
    monkeypatch: pytest.MonkeyPatch, status: int, text: str,
) -> None:
    import httpx
    from typer.testing import CliRunner

    from app.cli import app

    calls: list[str] = []
    real_client = httpx.Client

    def reply(request: httpx.Request) -> httpx.Response:
        calls.append(request.url.path)
        assert request.url.path == "/robots.txt", "запрошена запрещённая карточка"
        return httpx.Response(status, text=text)

    monkeypatch.setattr(httpx, "Client", lambda **options: real_client(
        transport=httpx.MockTransport(reply), **options,
    ))
    result = CliRunner().invoke(app, ["sources", "check", "--source", "medlineplus"])
    assert result.exit_code == 1
    assert calls == ["/robots.txt"]


def test_missing_robots_file_allows_explicit_live_probe(monkeypatch: pytest.MonkeyPatch) -> None:
    import httpx
    from typer.testing import CliRunner

    from app.cli import app

    real_client = httpx.Client
    calls: list[str] = []

    def reply(request: httpx.Request) -> httpx.Response:
        calls.append(request.url.path)
        if request.url.path == "/robots.txt":
            return httpx.Response(404)
        return httpx.Response(200, text="recipe")

    monkeypatch.setattr("app.commands.ingest.sleep", lambda _: None)
    monkeypatch.setattr(httpx, "Client", lambda **options: real_client(
        transport=httpx.MockTransport(reply), **options,
    ))
    result = CliRunner().invoke(app, ["sources", "check", "--source", "medlineplus"])
    assert result.exit_code == 0, result.output
    assert calls == ["/robots.txt", "/recipes/mushroom-bulgur-pilaf/"]
