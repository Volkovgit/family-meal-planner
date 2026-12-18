"""Потребительские регрессии простого рецепта и чтения старых снимков."""
from __future__ import annotations

import json
from decimal import Decimal
from pathlib import Path

import pytest
from pydantic import ValidationError
from sqlalchemy.orm import Session
from typer.testing import CliRunner

from app.cli import app
from app.db.models import RecipeRow
from app.db.session import session_scope
from app.services.contracts import MenuPlan, Nutrients, Recipe
from app.services.planner.portions import build_entry
from app.services.planner.search import generate
from app.services.planner.validate import validate_menu
from app.services.recipes.importer import import_jsonl
from app.services.recipes.service import CatalogService
from app.services.report import render_html, render_text
from tests.factories import make_ingredient, make_plan, make_recipe, make_request
from tests.test_web import client as client
from tests.test_web import factory, post


def simple_payload(source_id: str = "simple") -> dict:
    return {
        "title_ru": "Каша", "description": "Простой рецепт",
        "source": {"name": "manual", "source_id": source_id},
        "ingredients": [{"ingredient_id": 1, "quantity": "200", "unit": "g"}],
        "steps": ["Приготовьте ингредиенты из таблицы"], "base_servings": "2",
        "nutrition": {"per_portion": {"kcal": "600"}},
    }


def test_simple_recipe_lifecycle_and_portions(session: Session) -> None:
    catalog = CatalogService(session)
    catalog.add_ingredient(make_ingredient())
    saved = catalog.add_recipe(Recipe.model_validate(simple_payload()))
    approved = catalog.approve_recipe(saved.id)
    assert approved.schema_version == 2
    assert approved.approval_issues() == []
    assert approved.metadata.total_min is None and approved.tool_ids is None
    assert approved.portion_weight_g is None
    entry = build_entry(approved, 0, "obed", {"m1": Decimal("1.5")})
    assert entry.ingredients[0].quantity == Decimal(150)
    assert entry.portions[0].nutrients.kcal == Decimal(900)
    assert entry.portions[0].nutrients.protein_g is None
    assert entry.portions[0].weight_g is None
    updated = catalog.update_recipe(approved.model_copy(update={"description": "Новая версия"}))
    assert updated.revision == 2 and updated.status == "approved"
    assert catalog.get_recipe(saved.id).description == "Новая версия"
    with pytest.raises(ValueError, match=r"source\.name/source_id"):
        catalog.update_recipe(updated.model_copy(update={"source": approved.source.model_copy(
            update={"source_id": "other"},
        )}))


def test_calories_only_unknown_macros_remain_unknown() -> None:
    unknown = Nutrients(kcal=Decimal(600))
    known = Nutrients(kcal=Decimal(200), protein_g=Decimal(5), fat_g=Decimal(2), carbs_g=Decimal(20))
    assert unknown.scaled(Decimal("0.5")).kcal == Decimal(300)
    assert unknown.scaled(Decimal("0.5")).protein_g is None
    assert known.plus(unknown).kcal == Decimal(800)
    assert known.plus(unknown).protein_g is None


@pytest.mark.parametrize("version", [0, 3, "2", True, 2.0])
def test_recipe_rejects_unsupported_versions(version: object) -> None:
    with pytest.raises(ValidationError, match="schema_version"):
        Recipe.model_validate({**simple_payload(), "schema_version": version})


def test_legacy_recipe_and_nested_snapshot_are_lossless(session: Session) -> None:
    catalog = CatalogService(session)
    catalog.add_ingredient(make_ingredient())
    old = make_recipe().model_dump(mode="json")
    old["schema_version"] = 1
    old.pop("description")
    encoded = json.dumps(old, ensure_ascii=False)
    row = RecipeRow(id=1, source="manual", source_id="m1", revision=1,
                    status="approved", document_json=encoded)
    session.add(row)
    session.flush()
    loaded = catalog.get_recipe(1)
    assert loaded.description == "" and loaded.schema_version == 1
    assert loaded.model_dump(mode="json", exclude={"description"}) == old
    assert row.document_json == encoded
    historical = make_plan().model_dump(mode="json")
    historical["recipe_snapshots"][0]["recipe"] = old
    archive = json.dumps(historical, ensure_ascii=False)
    plan = MenuPlan.model_validate_json(archive)
    assert plan.recipe_snapshots[0].recipe.model_dump(mode="json", exclude={"description"}) == old
    changed = catalog.update_recipe(loaded.model_copy(update={"description": "Описание"}))
    assert changed.schema_version == 2
    assert changed.source == loaded.source and changed.metadata == loaded.metadata
    assert changed.nutrition == loaded.nutrition and changed.scale_rules == loaded.scale_rules
    assert MenuPlan.model_validate_json(archive).recipe_snapshots[0].recipe.description == ""


@pytest.mark.parametrize("basis", ["per_portion", "per_recipe"])
def test_minimal_jsonl_import_without_scraper_metadata(session: Session, tmp_path: Path, basis: str) -> None:
    catalog = CatalogService(session)
    catalog.add_ingredient(make_ingredient(name="Овсянка"))
    raw = {
        "source": "manual", "source_id": "minimal-import", "title_ru": "Каша",
        "description": "Описание из импорта", "servings_raw": "2",
        "ingredients_raw": [{"name": "Овсянка", "quantity_text": "0.2", "unit_text": "кг"}],
        "steps_raw": ["Приготовьте ингредиенты из таблицы"],
        "nutrition_raw": [{"values": {"kcal": "1200" if basis == "per_recipe" else "600"},
                           "basis": basis}],
    }
    path = tmp_path / "simple.jsonl"
    path.write_text(json.dumps(raw, ensure_ascii=False), encoding="utf-8")
    assert import_jsonl(session, path) == {"imported": 1, "noop": 0, "updated": 0, "errors": []}
    imported = catalog.list_recipes()[0]
    assert imported.approval_issues() == []
    assert imported.ingredients[0].quantity == Decimal(200)
    assert imported.nutrition.per_portion.kcal == Decimal(600)
    assert imported.nutrition.per_portion.protein_g is None
    assert imported.nutrition.per_100g is None and imported.portion_weight_g is None
    assert imported.source.content_hash is not None
    assert catalog.approve_recipe(imported.id).status == "approved"
    assert import_jsonl(session, path)["noop"] == 1
    raw["description"] = "Изменённое описание"
    path.write_text(json.dumps(raw, ensure_ascii=False), encoding="utf-8")
    assert import_jsonl(session, path)["updated"] == 1
    edited = catalog.get_recipe(imported.id)
    assert edited.description == "Изменённое описание" and edited.revision == 2
    assert edited.source.source_id == "minimal-import"
    assert any("description" in issue for issue in edited.issues)


def test_simple_recipes_generate_calorie_correct_menu_and_report(session: Session) -> None:
    catalog = CatalogService(session)
    ingredient = catalog.add_ingredient(make_ingredient())
    for number in range(9):
        saved = catalog.add_recipe(Recipe.model_validate(simple_payload(str(number))))
        catalog.approve_recipe(saved.id)
    request = make_request(budget_kopecks=None, store_id=None, no_repeat_days=2)
    result = generate(request=request, recipes=catalog.list_recipes(), prices=None,
                      ingredients={1: ingredient})
    assert result.status == "ready", result.reasons
    assert result.plan is not None
    assert validate_menu(result.plan, request).ok
    for day in range(7):
        for member in request.members:
            total = sum(portion.nutrients.kcal for entry in result.plan.entries if entry.day == day
                        for portion in entry.portions if portion.member_id == member.id)
            assert abs(total - member.kcal_target) <= member.kcal_target / 20
    assert all(portion.weight_g is None and portion.nutrients.protein_g is None
               for entry in result.plan.entries for portion in entry.portions)
    report = render_text(result.plan)
    assert "Простой рецепт" in report
    assert "None" not in render_html(result.plan)


def test_cli_add_approve_and_edit_minimal_recipe(tmp_path, monkeypatch, session_factory) -> None:
    monkeypatch.setattr("app.cli._bootstrap", lambda: None)
    monkeypatch.setattr("app.commands.recipes._factory", lambda: session_factory)
    with session_scope(session_factory) as session:
        CatalogService(session).add_ingredient(make_ingredient())
    path = tmp_path / "recipe.json"
    payload = simple_payload()
    payload.pop("source")
    path.write_text(json.dumps(payload), encoding="utf-8")
    runner = CliRunner()
    for args in (["add", "--file", str(path)], ["approve", "--id", "1"]):
        result = runner.invoke(app, ["recipes", *args])
        assert result.exit_code == 0, result.exception
    with session_scope(session_factory) as session:
        original_source = CatalogService(session).get_recipe(1).source
        assert original_source.name == "manual" and original_source.source_id
    payload.update({"id": 1, "title_ru": "Новая каша", "status": "approved"})
    path.write_text(json.dumps(payload), encoding="utf-8")
    edited = runner.invoke(app, ["recipes", "edit", "--file", str(path)])
    assert edited.exit_code == 0, edited.exception
    with session_scope(session_factory) as session:
        recipe = CatalogService(session).get_recipe(1)
        assert recipe.title_ru == "Новая каша" and recipe.revision == 2
        assert recipe.status == "approved" and recipe.metadata.total_min is None
        assert recipe.source == original_source


def test_web_simple_create_edit_and_stale_guard(client) -> None:
    with session_scope(factory(client)) as session:
        CatalogService(session).add_ingredient(make_ingredient())
    form = {
        "editor": "simple", "title_ru": "Каша", "description": "Простой рецепт",
        "steps": "Приготовьте ингредиенты",
        "base_servings": "2", "kcal": "600", "total_min": "", "ingredient_id": "1",
        "quantity": "200", "unit": "g", "action": "approve",
    }
    assert post(client, "/catalog/recipe", form).status_code == 303
    with session_scope(factory(client)) as session:
        recipe = CatalogService(session).list_recipes()[0]
        assert recipe.status == "approved" and recipe.metadata.total_min is None
    from app.web.routes.pages import fingerprint
    form.update({"expected": fingerprint(recipe.model_dump_json()), "recipe_id": str(recipe.id),
                 "title_ru": "Другая каша", "source_name": "tampered", "source_id": "tampered"})
    assert post(client, "/catalog/recipe", form).status_code == 303
    assert post(client, "/catalog/recipe", form).status_code == 409
    with session_scope(factory(client)) as session:
        edited = CatalogService(session).get_recipe(recipe.id)
        assert edited.source == recipe.source
        assert edited.title_ru == "Другая каша" and edited.revision == 2
    # P1-03: список админ-каталога доступен в режиме «Админ» (в user-режиме — заглушка).
    client.cookies.set("mp_mode", "admin")
    try:
        assert "Простой рецепт" in client.get("/catalog?kind=recipe").text
    finally:
        client.cookies.delete("mp_mode")


def test_web_simple_edit_preserves_legacy_extras(client) -> None:
    from app.services.recipes.seed_tools import seed
    from app.web.routes.pages import fingerprint
    with session_scope(factory(client)) as session:
        catalog = CatalogService(session)
        catalog.add_ingredient(make_ingredient())
        seed(session)
        legacy = catalog.add_recipe(make_recipe())
    form = {
        "editor": "simple", "recipe_id": str(legacy.id),
        "expected": fingerprint(legacy.model_dump_json()), "title_ru": legacy.title_ru,
        "description": "Сохранены дополнительные данные", "steps": "\n".join(legacy.steps),
        "base_servings": str(legacy.base_servings), "kcal": "500", "total_min": "30",
        "ingredient_id": "1", "quantity": "200", "unit": "g", "action": "approve",
    }
    assert post(client, "/catalog/recipe", form).status_code == 303
    with session_scope(factory(client)) as session:
        edited = CatalogService(session).get_recipe(legacy.id)
        assert edited.source == legacy.source and edited.tool_ids == legacy.tool_ids
        assert edited.metadata == legacy.metadata and edited.portion_rules == legacy.portion_rules
        assert edited.scale_rules == legacy.scale_rules and edited.portion_weight_g == legacy.portion_weight_g
        assert edited.nutrition.per_portion.kcal == Decimal(500)
        assert edited.nutrition.per_portion.protein_g == legacy.nutrition.per_portion.protein_g
        assert edited.approval_issues() == []


def test_cli_partial_edit_preserves_legacy_metadata_and_identity(
    tmp_path, monkeypatch, session_factory,
) -> None:
    from app.services.recipes.seed_tools import seed
    monkeypatch.setattr("app.cli._bootstrap", lambda: None)
    monkeypatch.setattr("app.commands.recipes._factory", lambda: session_factory)
    with session_scope(session_factory) as session:
        catalog = CatalogService(session)
        catalog.add_ingredient(make_ingredient())
        seed(session)
        original = catalog.add_recipe(make_recipe())
    path = tmp_path / "edit.json"
    path.write_text(json.dumps({"id": original.id, "description": "Только описание"}), encoding="utf-8")
    result = CliRunner().invoke(app, ["recipes", "edit", "--file", str(path)])
    assert result.exit_code == 0, result.exception
    with session_scope(session_factory) as session:
        edited = CatalogService(session).get_recipe(original.id)
        assert edited.description == "Только описание" and edited.revision == original.revision + 1
        assert edited.model_dump(exclude={"description", "revision"}) == original.model_dump(
            exclude={"description", "revision"},
        )
