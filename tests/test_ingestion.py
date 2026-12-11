"""Тесты модуля ingestion: fetch (MockTransport), парсер food.ru, export, manifest.

Офлайн: сеть не используется. tests/fixtures/food_ru_sample.html — реальный
артефакт пробы (data/source-checks); остальные HTML — synthetic fixtures.
"""
from __future__ import annotations

import hashlib
import json
from datetime import UTC, datetime
from decimal import Decimal
from pathlib import Path
from typing import Any

import httpx
import pytest

from app.ingestion.export import export_jsonl, iter_jsonl, parse_dir
from app.ingestion.fetch import SourceBlocked, fetch_urls
from app.ingestion.manifest import ManifestEntry, canonical_url, load_manifest, save_manifest
from app.ingestion.sources.food_ru import FoodRuParser
from app.services.contracts import SourceArtifact

FIXTURES = Path(__file__).parent / "fixtures"
REAL_ARTIFACT = FIXTURES / "food_ru_sample.html"  # реальный артефакт пробы food.ru

FETCHED_AT = datetime(2026, 12, 2, tzinfo=UTC)


def _artifact(html_path: Path, source_id: str = "synthetic-1") -> SourceArtifact:
    return SourceArtifact(
        source="food_ru",
        source_id=source_id,
        url="https://food.ru/recipes/synthetic",
        fetched_at=FETCHED_AT,
        content_hash="0" * 64,
        parser_version="1",
        local_path=str(html_path),
    )


def _base_ld(**over: Any) -> dict[str, Any]:
    """Synthetic JSON-LD @type=Recipe (не реальные данные)."""
    ld: dict[str, Any] = {
        "@context": "https://schema.org",
        "@type": "Recipe",
        "name": "Тестовый рецепт",
        "recipeYield": "2 порции",
        "prepTime": "PT5M",
        "totalTime": "PT15M",
        "recipeIngredient": ["Вода 100 г"],
        "recipeInstructions": [{"@type": "HowToStep", "position": 1, "text": "Смешать."}],
        "nutrition": {
            "calories": "50 кКал",
            "proteinContent": "1 грамм",
            "fatContent": "1 грамм",
            "carbohydrateContent": "10 грамм",
        },
    }
    ld.update(over)
    return ld


def _synthetic_html(ld: dict[str, Any] | None, h1: str | None = None) -> str:
    parts = ["<html><head>"]
    if ld is not None:
        parts.append(
            '<script type="application/ld+json">'
            + json.dumps(ld, ensure_ascii=False)
            + "</script>"
        )
    parts.append("</head><body>")
    if h1 is not None:
        parts.append(f"<h1>{h1}</h1>")
    parts.append("</body></html>")
    return "".join(parts)


def test_food_ru_preserves_description_and_calories_without_macros(tmp_path: Path) -> None:
    path = tmp_path / "simple.html"
    path.write_text(_synthetic_html(_base_ld(
        description="<p>Простой &amp; полезный завтрак</p>",
        nutrition={"calories": "50 кКал"},
    )), encoding="utf-8")
    recipe = FoodRuParser().parse(_artifact(path))
    assert recipe.description == "Простой & полезный завтрак"
    assert recipe.nutrition_raw[0].values.kcal == Decimal(50)
    assert recipe.nutrition_raw[0].values.protein_g is None
    assert not any(issue.startswith("nutrition_missing") for issue in recipe.issues)


# ------------------------------------------------------------------ parser


def test_parse_real_food_ru_sample() -> None:
    """Реальный артефакт пробы: data/source-checks/artifacts/food_ru_sample.html."""
    recipe = FoodRuParser().parse(_artifact(REAL_ARTIFACT, "182995-ovsianaia-kasha-1691871784"))

    assert recipe.title_ru == "Овсяная каша на каждый день"
    assert recipe.servings_raw == "3 порции"

    assert [i.name for i in recipe.ingredients_raw] == ["Овсянка", "Молоко", "Вода"]
    assert [i.quantity_text for i in recipe.ingredients_raw] == ["100", "150", "100"]
    assert all(i.unit_text == "г" for i in recipe.ingredients_raw)

    assert len(recipe.nutrition_raw) == 1
    nut = recipe.nutrition_raw[0]
    assert nut.basis == "per_100g_raw"
    assert nut.basis_text is not None and "сырых продуктов" in nut.basis_text
    assert nut.values.kcal == Decimal("120.43")
    assert nut.values.protein_g == Decimal("4.71")
    assert nut.values.fat_g == Decimal("2.81")
    assert nut.values.carbs_g == Decimal("19.01")

    assert len(recipe.steps_raw) == 5
    assert recipe.steps_raw[0] == "Подготовим все ингредиенты."
    assert recipe.steps_raw[1].startswith("В холодную воду")
    assert recipe.steps_raw[-1].startswith("Каша готова!")

    assert recipe.metadata_raw.active_min_raw == "PT10M"
    assert recipe.metadata_raw.total_min_raw == "PT20M"

    assert recipe.tools_raw.names is None
    assert recipe.portion_weight_g_raw is None
    assert recipe.cooked_yield_g_raw is None


def test_parse_name_with_percent_and_quantity(tmp_path: Path) -> None:
    """«Творог 5% 200 г»: процент в названии не становится количеством."""
    html = _synthetic_html(_base_ld(recipeIngredient=["Творог 5% 200 г"]))
    path = tmp_path / "percent.html"
    path.write_text(html, encoding="utf-8")
    recipe = FoodRuParser().parse(_artifact(path))
    item = recipe.ingredients_raw[0]
    assert item.name == "Творог 5%"
    assert item.quantity_text == "200"
    assert item.unit_text == "г"


def test_parse_grams_equivalent_from_unit(tmp_path: Path) -> None:
    """«1 шт. = 210 г»: штука и граммовка разбираются отдельно."""
    html = _synthetic_html(_base_ld(recipeIngredient=["Баклажан 1 шт. = 210 г"]))
    path = tmp_path / "grams.html"
    path.write_text(html, encoding="utf-8")
    recipe = FoodRuParser().parse(_artifact(path))
    item = recipe.ingredients_raw[0]
    assert item.quantity_text == "1"
    assert item.unit_text == "шт."
    assert item.grams_equivalent_text == "210"


def test_parse_to_taste_and_fractions(tmp_path: Path) -> None:
    # synthetic fixture: «по вкусу» и дробные количества
    html = _synthetic_html(
        _base_ld(
            recipeIngredient=[
                "Соль по вкусу",
                "Сахар 1/2 стакана",
                "Мука 1 1/2 стакана",
                "Яйцо 2 шт",
            ]
        )
    )
    path = tmp_path / "synthetic.html"
    path.write_text(html, encoding="utf-8")
    recipe = FoodRuParser().parse(_artifact(path))

    salt, sugar, flour, egg = recipe.ingredients_raw
    assert salt.quantity_text is None
    assert salt.unit_text is None
    assert any(i.startswith("quantity_unspecified") for i in recipe.issues)
    assert sugar.quantity_text == "1/2"
    assert sugar.unit_text == "стакана"
    assert flour.quantity_text == "1 1/2"
    assert flour.unit_text == "стакана"
    assert egg.quantity_text == "2"
    assert egg.unit_text == "шт"


def test_parse_no_jsonld_gives_issue_not_exception(tmp_path: Path) -> None:
    # synthetic fixture: страница без JSON-LD
    path = tmp_path / "no_ld.html"
    path.write_text("<html><body><h1>Просто текст</h1></body></html>", encoding="utf-8")
    recipe = FoodRuParser().parse(_artifact(path))
    assert "no_jsonld" in recipe.issues
    assert recipe.title_ru is None
    assert recipe.ingredients_raw == []
    assert recipe.steps_raw == []


def test_parse_title_mismatch_html_issue(tmp_path: Path) -> None:
    # synthetic fixture: h1 расходится с JSON-LD name
    path = tmp_path / "mismatch.html"
    path.write_text(_synthetic_html(_base_ld(), h1="Другое название"), encoding="utf-8")
    recipe = FoodRuParser().parse(_artifact(path))
    assert any(i.startswith("title_mismatch_html") for i in recipe.issues)


def test_parse_steps_sorted_by_position(tmp_path: Path) -> None:
    # synthetic fixture: шаги не по порядку в JSON-LD
    steps = [
        {"@type": "HowToStep", "position": 2, "text": "Второй."},
        {"@type": "HowToStep", "position": 1, "text": "Первый."},
    ]
    path = tmp_path / "steps.html"
    path.write_text(_synthetic_html(_base_ld(recipeInstructions=steps)), encoding="utf-8")
    recipe = FoodRuParser().parse(_artifact(path))
    assert recipe.steps_raw == ["Первый.", "Второй."]


# ------------------------------------------------------------------- fetch


def _mock_client(handler: Any) -> httpx.Client:
    return httpx.Client(transport=httpx.MockTransport(handler))


def test_fetch_saves_artifact_and_meta(tmp_path: Path) -> None:
    body = b"<html><body>ok recipe page</body></html>"
    client = _mock_client(lambda req: httpx.Response(200, content=body))
    entries = [ManifestEntry(source_id="r1", url="https://food.ru/recipes/r1")]
    artifacts = fetch_urls(entries, "food_ru", tmp_path, client=client)

    assert len(artifacts) == 1
    art = artifacts[0]
    assert art.http_status == 200
    assert art.content_hash == hashlib.sha256(body).hexdigest()
    html_path = tmp_path / "food_ru" / "r1.html"
    meta_path = tmp_path / "food_ru" / "r1.meta.json"
    assert html_path.read_bytes() == body
    meta = SourceArtifact.model_validate_json(meta_path.read_text(encoding="utf-8"))
    assert meta.content_hash == art.content_hash
    assert meta.source_id == "r1"


def test_fetch_resume_skips_existing(tmp_path: Path) -> None:
    calls = 0

    def handler(req: httpx.Request) -> httpx.Response:
        nonlocal calls
        calls += 1
        return httpx.Response(200, content=b"<html>ok</html>")

    entries = [ManifestEntry(source_id="r1", url="https://food.ru/recipes/r1")]
    fetch_urls(entries, "food_ru", tmp_path, client=_mock_client(handler))
    again = fetch_urls(entries, "food_ru", tmp_path, client=_mock_client(handler))
    assert calls == 1  # resume: повторный запрос не выполнялся
    assert again[0].source_id == "r1"

    fetch_urls(entries, "food_ru", tmp_path, force=True, client=_mock_client(handler))
    assert calls == 2


def test_fetch_429_blocks_source(tmp_path: Path) -> None:
    client = _mock_client(lambda req: httpx.Response(429, content=b"too many"))
    entries = [ManifestEntry(source_id="r1", url="https://food.ru/recipes/r1")]
    with pytest.raises(SourceBlocked):
        fetch_urls(entries, "food_ru", tmp_path, client=client)


def test_fetch_captcha_marker_blocks_source(tmp_path: Path) -> None:
    body = "<html><body>Подтвердите, что вы не робот: captcha</body></html>".encode()
    client = _mock_client(lambda req: httpx.Response(200, content=body))
    entries = [ManifestEntry(source_id="r1", url="https://food.ru/recipes/r1")]
    with pytest.raises(SourceBlocked):
        fetch_urls(entries, "food_ru", tmp_path, client=client)


def test_fetch_pause_between_requests(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    sleeps: list[float] = []
    monkeypatch.setattr("app.ingestion.fetch.time.sleep", sleeps.append)
    client = _mock_client(lambda req: httpx.Response(200, content=b"<html>ok</html>"))
    entries = [
        ManifestEntry(source_id="r1", url="https://food.ru/recipes/r1"),
        ManifestEntry(source_id="r2", url="https://food.ru/recipes/r2"),
        ManifestEntry(source_id="r3", url="https://food.ru/recipes/r3"),
    ]
    fetch_urls(entries, "food_ru", tmp_path, pause_s=2.0, client=client)
    assert sleeps == [2.0, 2.0]  # пауза перед каждым запросом, кроме первого


def test_fetch_retries_network_errors(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    sleeps: list[float] = []
    monkeypatch.setattr("app.ingestion.fetch.time.sleep", sleeps.append)
    calls = 0

    def handler(req: httpx.Request) -> httpx.Response:
        nonlocal calls
        calls += 1
        if calls < 3:
            raise httpx.ConnectError("boom", request=req)
        return httpx.Response(200, content=b"<html>ok</html>")

    entries = [ManifestEntry(source_id="r1", url="https://food.ru/recipes/r1")]
    artifacts = fetch_urls(entries, "food_ru", tmp_path, client=_mock_client(handler))
    assert calls == 3
    assert artifacts[0].http_status == 200
    assert sleeps == [2.0, 2.0]


# ----------------------------------------------------------------- manifest


def test_canonical_url_strips_tracking() -> None:
    url = "https://food.ru/recipes/1-x?utm_source=nl&utm_medium=email&id=5&fbclid=abc#frag"
    assert canonical_url(url) == "https://food.ru/recipes/1-x?id=5"


def test_manifest_roundtrip(tmp_path: Path) -> None:
    entries = [
        ManifestEntry(source_id="1-x", url="https://food.ru/recipes/1-x", meal_hint="zavtrak"),
        ManifestEntry(source_id="2-y", url="https://food.ru/recipes/2-y", meal_hint=None),
    ]
    path = tmp_path / "m.yaml"
    save_manifest(entries, path)
    assert load_manifest(path) == entries


def test_manifest_derives_source_id(tmp_path: Path) -> None:
    path = tmp_path / "m.yaml"
    path.write_text(
        "- url: https://food.ru/recipes/182995-ovsianaia-kasha-1691871784?utm_source=x\n"
        "  meal_hint: zavtrak\n",
        encoding="utf-8",
    )
    (entry,) = load_manifest(path)
    assert entry.source_id == "182995-ovsianaia-kasha-1691871784"
    assert entry.meal_hint == "zavtrak"
    assert "utm_source" not in entry.url


@pytest.mark.parametrize("source_id", ["../escape", "/absolute", "a/b", "a\\b"])
def test_manifest_rejects_path_traversal(source_id: str) -> None:
    with pytest.raises(ValueError):
        ManifestEntry(source_id=source_id, url="https://food.ru/recipes/1")


def test_fetch_parse_keeps_manifest_meal_hint(tmp_path: Path) -> None:
    page = _synthetic_html(_base_ld()).encode()
    client = _mock_client(lambda req: httpx.Response(200, content=page))
    fetch_urls([ManifestEntry(source_id="r1", url="https://food.ru/recipes/r1",
                              meal_hint="obed")], "food_ru", tmp_path, client=client)
    recipes, errors = parse_dir(tmp_path / "food_ru", FoodRuParser())
    assert not errors
    assert recipes[0].metadata_raw.meal_hints == ["obed"]


def test_embedded_captcha_script_is_not_a_blocked_recipe(tmp_path: Path) -> None:
    page = _synthetic_html(_base_ld()).replace("</head>", '<script src="/captcha.js"></script></head>')
    client = _mock_client(lambda req: httpx.Response(200, content=page.encode()))
    artifacts = fetch_urls([ManifestEntry(source_id="r1", url="https://food.ru/recipes/r1")],
                           "food_ru", tmp_path, client=client)
    assert FoodRuParser().parse(artifacts[0]).title_ru is not None


# ------------------------------------------------------------------- export


def test_export_iter_roundtrip(tmp_path: Path) -> None:
    path = tmp_path / "a.html"
    path.write_text(_synthetic_html(_base_ld()), encoding="utf-8")
    parser = FoodRuParser()
    recipes = [parser.parse(_artifact(path, f"synthetic-{n}")) for n in range(2)]
    out = export_jsonl(recipes, tmp_path / "out.jsonl")
    loaded = list(iter_jsonl(out))
    assert loaded == recipes


def test_parse_dir_collects_errors(tmp_path: Path) -> None:
    raw = tmp_path / "raw"
    raw.mkdir()
    # хорошая карточка (synthetic fixture)
    good_html = raw / "good.html"
    good_html.write_text(_synthetic_html(_base_ld()), encoding="utf-8")
    good_meta = _artifact(good_html, "good")
    (raw / "good.meta.json").write_text(good_meta.model_dump_json(), encoding="utf-8")
    # битый meta-файл
    (raw / "broken.meta.json").write_text("{not json", encoding="utf-8")
    # meta без html — parse падает, ошибка в отчёт
    missing = _artifact(raw / "missing.html", "missing")
    (raw / "missing.meta.json").write_text(missing.model_dump_json(), encoding="utf-8")
    # дубликат source_id
    (raw / "good2.meta.json").write_text(good_meta.model_dump_json(), encoding="utf-8")

    recipes, errors = parse_dir(raw, FoodRuParser())
    assert [r.source_id for r in recipes] == ["good"]
    assert len(errors) == 3
    assert any("broken.meta.json" in e for e in errors)
    assert any("missing.meta.json" in e for e in errors)
    assert any("duplicate" in e for e in errors)
