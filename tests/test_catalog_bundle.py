"""Пакеты синтетические; проверяется перенос ссылок и сохранность пользовательской БД."""
from __future__ import annotations

import hashlib
from decimal import Decimal
from pathlib import Path

import pytest
from pydantic import ValidationError
from sqlalchemy.orm import Session, sessionmaker
from typer.testing import CliRunner

from app.cli import app
from app.db.session import session_scope
from app.services.contracts import RecipeIngredient, Tool
from app.services.planner.filtering import filter_recipes
from app.services.recipes.bundle import CatalogBundle, import_bundle
from app.services.recipes.service import CatalogService
from tests.factories import make_ingredient, make_recipe, make_request


@pytest.fixture()
def bundle() -> CatalogBundle:
    recipe = make_recipe(id=71001, tools=["oven"])
    recipe.source.name = "synthetic"
    recipe.source.content_hash = hashlib.sha256(b"synthetic-source-v1").hexdigest()
    recipe.ingredients[0].ingredient_id = 71000
    return CatalogBundle(
        ingredients=[make_ingredient(id=71000, composition_reviewed=True)],
        tools=[Tool(id="oven", name="Духовка", kind="appliance")], recipes=[recipe],
    )


def test_remaps_references_preserves_user_ingredient_and_approves(
    session: Session, bundle: CatalogBundle,
) -> None:
    catalog = CatalogService(session)
    old = catalog.add_ingredient(make_ingredient(id=0, composition_reviewed=False))
    import_bundle(session, bundle)
    stored = catalog.list_recipes()[0]
    assert stored.status == "approved"
    assert stored.ingredients[0].ingredient_id == old.id != 71000
    assert stored.ingredients[0].quantity == Decimal(200)
    assert stored.source.content_hash == bundle.recipes[0].source.content_hash
    assert catalog.list_ingredients()[0] == old


def test_repeat_keeps_manual_changes(session: Session, bundle: CatalogBundle) -> None:
    import_bundle(session, bundle)
    catalog = CatalogService(session)
    stored = catalog.list_recipes()[0]
    stored.title_ru = "Исправленная пользователем карточка"
    stored.ingredients[0].quantity = Decimal(250)
    edited = catalog.update_recipe(stored)
    import_bundle(session, bundle)
    assert catalog.get_recipe(stored.id) == edited


def test_changed_source_rolls_back_whole_package(session: Session, bundle: CatalogBundle) -> None:
    import_bundle(session, bundle)
    catalog = CatalogService(session)
    old = catalog.list_recipes()[0]
    changed = bundle.model_copy(deep=True)
    changed.ingredients.append(make_ingredient(id=72000, name="Новое зерно"))
    new = changed.recipes[0].model_copy(deep=True)
    new.source.source_id = "new-source"
    changed.recipes.insert(0, new)
    changed.recipes[1].source.content_hash = hashlib.sha256(b"changed-source").hexdigest()
    with pytest.raises(ValueError, match="исходник изменился"):
        import_bundle(session, changed)
    assert catalog.list_recipes() == [old]
    assert not any(item.name == "Новое зерно" for item in catalog.list_ingredients())


def test_invalid_approval_rolls_back_references(session: Session, bundle: CatalogBundle) -> None:
    bundle.recipes[0].nutrition.per_portion = None
    with pytest.raises(ValueError, match="нельзя утвердить"):
        import_bundle(session, bundle)
    catalog = CatalogService(session)
    assert catalog.list_recipes() == []
    assert catalog.list_ingredients() == []
    assert catalog.list_tools() == []


@pytest.mark.parametrize("missing", ["ingredient", "tool", "hash"])
def test_incomplete_portable_bundle_rejected(bundle: CatalogBundle, missing: str) -> None:
    if missing == "ingredient":
        bundle.ingredients = []
    elif missing == "tool":
        bundle.tools = []
    else:
        bundle.recipes[0].source.content_hash = None
    with pytest.raises(ValidationError):
        CatalogBundle.model_validate_json(bundle.model_dump_json())


def test_same_food_reuses_canonical_id_but_does_not_guess_conversion(
    session: Session, bundle: CatalogBundle,
) -> None:
    second = bundle.ingredients[0].model_copy(update={"id": 72000, "unit": "ml"})
    bundle.ingredients.append(second)
    bundle.recipes[0].ingredients.append(RecipeIngredient(
        ingredient_id=72000, quantity=Decimal(10), unit="ml",
    ))
    with pytest.raises(ValueError, match="нужна явная конверсия"):
        import_bundle(session, bundle)
    assert CatalogService(session).list_recipes() == []


def test_cli_bundle_imports_real_documents_and_repeats_safely(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, session_factory: sessionmaker[Session],
    bundle: CatalogBundle,
) -> None:
    monkeypatch.setattr("app.commands.recipes._factory", lambda: session_factory)
    monkeypatch.setattr("app.cli._bootstrap", lambda: None)
    path = tmp_path / "bundle.json"
    path.write_text(bundle.model_dump_json(), encoding="utf-8")
    for _ in range(2):
        result = CliRunner().invoke(app, ["recipes", "import-bundle", "--file", str(path)])
        assert result.exit_code == 0, result.output
    with session_scope(session_factory) as session:
        recipes = CatalogService(session).list_recipes()
        assert len(recipes) == 1 and recipes[0].status == "approved"
        assert recipes[0].title_ru == bundle.recipes[0].title_ru


@pytest.mark.parametrize("collection", ["ingredients", "tools"])
def test_duplicate_registry_ids_rejected(bundle: CatalogBundle, collection: str) -> None:
    items = getattr(bundle, collection)
    items.append(items[0].model_copy(deep=True))
    with pytest.raises(ValidationError, match="повторяющиеся"):
        CatalogBundle.model_validate_json(bundle.model_dump_json())


@pytest.mark.parametrize("declared_by", ["existing", "incoming"])
def test_alias_keeps_hard_ingredient_exclusion_effective(
    session: Session, bundle: CatalogBundle, declared_by: str,
) -> None:
    catalog = CatalogService(session)
    bundle.recipes[0].source.name = "manual"
    original = catalog.add_ingredient(make_ingredient(
        id=0, composition_reviewed=True,
        aliases=["Крупа овсяная"] if declared_by == "existing" else [],
    ))
    bundle.ingredients[0].name = "Крупа овсяная"
    if declared_by == "incoming":
        bundle.ingredients[0].aliases = [original.name]
    import_bundle(session, bundle)
    recipe = catalog.list_recipes()[0]
    ingredients = {item.id: item for item in catalog.list_ingredients()}
    assert recipe.ingredients[0].ingredient_id == original.id
    assert filter_recipes([recipe], make_request(), ingredients).total() > 0
    assert filter_recipes(
        [recipe], make_request(excluded_ingredient_ids=[original.id]), ingredients,
    ).total() == 0


def test_ambiguous_alias_does_not_choose_arbitrary_food(
    session: Session, bundle: CatalogBundle,
) -> None:
    catalog = CatalogService(session)
    catalog.add_ingredient(make_ingredient(id=0, name="Овёс", aliases=["Крупа"]))
    catalog.add_ingredient(make_ingredient(id=0, name="Рис", aliases=["Крупа"]))
    bundle.ingredients[0].name = "Крупа"
    with pytest.raises(ValueError, match="неоднозначный"):
        import_bundle(session, bundle)
    assert catalog.list_recipes() == []
