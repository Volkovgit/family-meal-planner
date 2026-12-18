"""Тесты импорта RawRecipe → Recipe (synthetic фикстуры, офлайн)."""
from __future__ import annotations

import json
from datetime import UTC, datetime
from decimal import Decimal
from pathlib import Path

import pytest
from sqlalchemy.orm import Session

from app.services.contracts import (
    IngredientRaw,
    ManualOverride,
    MetadataRaw,
    Nutrients,
    NutritionRaw,
    RawRecipe,
    ToolsRaw,
    Unit,
)
from app.services.recipes.importer import import_jsonl, import_raw_recipe

NUT = Nutrients(kcal=Decimal("150"), protein_g=Decimal("6"),
                fat_g=Decimal("5"), carbs_g=Decimal("18"))


def make_raw(source_id: str = "s1", content_hash: str = "hash-1",
             **over: object) -> RawRecipe:
    base: dict[str, object] = dict(
        source="synthetic_src",
        source_id=source_id,
        url="https://example.invalid/r/1",
        fetched_at=datetime(2026, 12, 1, tzinfo=UTC),
        content_hash=content_hash,
        parser_version="test-1",
        title_ru="Синтетический суп",
        ingredients_raw=[IngredientRaw(name="свёкла", quantity_text="200",
                                       unit_text="г")],
        tools_raw=ToolsRaw(names=["stove", "pot"]),
        steps_raw=["Налить воду", "Доварить"],
        servings_raw="4",
        portion_weight_g_raw="300",
        nutrition_raw=[NutritionRaw(values=NUT, basis="per_100g_cooked",
                                    reference_mass_g=Decimal("300"))],
        metadata_raw=MetadataRaw(meal_hints=["obed"], total_min_raw="40"),
    )
    base.update(over)
    return RawRecipe(**base)


def resolve_ok(raw_ing: IngredientRaw) -> tuple[int, Unit, Decimal] | None:
    if raw_ing.name == "свёкла":
        return 1, "g", Decimal("200")
    return None


def resolve_none(raw_ing: IngredientRaw) -> None:
    return None


def test_import_parses_servings_with_unit(session: Session) -> None:
    """Food.ru отдаёт «3 порции», а не чистое число."""
    raw = make_raw(servings_raw="3 порции")
    recipe = import_raw_recipe(session, raw, resolve_ok)
    assert recipe.base_servings == Decimal("3")
    assert not any("не распознано число порций" in issue for issue in recipe.issues)


def test_import_cooked_basis_fills_both_forms(session: Session) -> None:
    recipe = import_raw_recipe(session, make_raw(), resolve_ok)
    assert recipe.nutrition.per_100g == NUT
    assert recipe.nutrition.per_portion is not None
    assert recipe.nutrition.per_portion.kcal == Decimal("450")  # 150 * 300/100
    assert recipe.nutrition.precision == "source"
    assert recipe.issues == []
    assert recipe.status == "raw"
    assert recipe.tool_ids == ["stove", "pot"]
    assert recipe.metadata.primary_meal == "obed"


def test_import_per_100g_raw_not_in_per_100g(session: Session) -> None:
    raw = make_raw(nutrition_raw=[NutritionRaw(values=NUT, basis="per_100g_raw")])
    recipe = import_raw_recipe(session, raw, resolve_ok)
    assert recipe.nutrition.per_100g is None
    assert recipe.nutrition.per_portion is None
    assert recipe.nutrition.precision == "unknown"
    assert recipe.nutrition.source_notes is not None
    assert "per_100g_raw" in recipe.nutrition.source_notes
    assert recipe.status == "needs_review"


def test_import_per_portion_with_reference_mass(session: Session) -> None:
    raw = make_raw(nutrition_raw=[
        NutritionRaw(values=NUT, basis="per_portion", reference_mass_g=Decimal("300"))
    ])
    recipe = import_raw_recipe(session, raw, resolve_ok)
    assert recipe.nutrition.per_portion == NUT
    assert recipe.nutrition.per_100g is not None
    assert recipe.nutrition.per_100g.kcal == Decimal("50")  # 150 * 100/300
    assert recipe.nutrition.precision == "source"


def test_import_per_portion_without_mass_preserves_calories(session: Session) -> None:
    raw = make_raw(portion_weight_g_raw=None,
                   nutrition_raw=[NutritionRaw(values=NUT, basis="per_portion")])
    recipe = import_raw_recipe(session, raw, resolve_ok)
    assert recipe.nutrition.per_portion == NUT
    assert recipe.nutrition.per_100g is None
    assert recipe.issues == []


def test_import_tools_unknown(session: Session) -> None:
    raw = make_raw(tools_raw=ToolsRaw(names=None))
    recipe = import_raw_recipe(session, raw, resolve_ok)
    assert recipe.tool_ids is None
    assert recipe.issues == []
    assert recipe.status == "raw"


def test_import_unresolved_ingredient_is_issue(session: Session) -> None:
    recipe = import_raw_recipe(session, make_raw(), resolve_none)
    assert recipe.ingredients == []
    assert any("не сопоставлен: свёкла" in i for i in recipe.issues)


def test_reimport_same_hash_noop(session: Session) -> None:
    first = import_raw_recipe(session, make_raw(), resolve_ok)
    again = import_raw_recipe(session, make_raw(), resolve_ok)
    assert again.id == first.id
    assert again.revision == first.revision


def test_reimport_changed_hash_bumps_revision_keeps_overrides(session: Session) -> None:
    first = import_raw_recipe(session, make_raw(), resolve_ok)
    # ручная поправка
    first.metadata.total_min = 37
    first = first.model_copy(update={
        "manual_overrides": [ManualOverride(field="metadata.total_min",
                                            basis="замер", date=datetime(2026, 12, 1).date())]
    })
    from app.db.models import RecipeRow
    row = session.get(RecipeRow, first.id)
    assert row is not None
    row.document_json = first.model_dump_json()

    changed = make_raw(
        content_hash="hash-2", title_ru="Суп новый",
        metadata_raw=MetadataRaw(meal_hints=["obed"], total_min_raw="70"),
    )
    updated = import_raw_recipe(session, changed, resolve_ok)
    assert updated.id == first.id
    assert updated.revision == first.revision + 1
    assert len(updated.manual_overrides) == 1
    assert updated.manual_overrides[0].field == "metadata.total_min"
    assert updated.metadata.total_min == 37
    assert any("изменено поле при реимпорте: title_ru" in i for i in updated.issues)
    assert updated.status == "needs_review"


def test_import_jsonl_report(session: Session, tmp_path: Path) -> None:
    r1 = make_raw(source_id="a")
    r2 = make_raw(source_id="b", nutrition_raw=[
        NutritionRaw(values=NUT, basis="per_100g_raw")])
    path = tmp_path / "raw.jsonl"
    lines = [r1.model_dump_json(), r2.model_dump_json(), "не json"]
    path.write_text("\n".join(lines), encoding="utf-8")

    # резолвер по умолчанию: пустой справочник → ингредиенты не сопоставлятся,
    # но это issues карточки, не ошибки импорта
    report = import_jsonl(session, path)
    assert report["imported"] == 2
    assert report["noop"] == 0
    assert report["updated"] == 0
    errors = report["errors"]
    assert isinstance(errors, list) and len(errors) == 1

    # повторный прогон — все no-op
    report2 = import_jsonl(session, path)
    assert report2["noop"] == 2
    assert report2["imported"] == 0

    # изменённый hash — updated
    r1_new = make_raw(source_id="a", content_hash="hash-2")
    path.write_text(r1_new.model_dump_json(), encoding="utf-8")
    report3 = import_jsonl(session, path)
    assert report3["updated"] == 1


def test_import_jsonl_roundtrip_json(session: Session, tmp_path: Path) -> None:
    path = tmp_path / "one.jsonl"
    path.write_text(json.dumps(json.loads(make_raw().model_dump_json())),
                    encoding="utf-8")
    report = import_jsonl(session, path)
    assert report["imported"] == 1


def test_import_absolute_quantity_becomes_visible_review_issue(session: Session) -> None:
    recipe = import_raw_recipe(
        session, make_raw(steps_raw=["Добавьте 200 г свёклы", "Варите 20 минут"]), resolve_ok,
    )
    assert any("абсолютное количество" in issue for issue in recipe.issues)
    assert recipe.status == "needs_review"


def test_source_conflicting_times_stays_reviewable(session: Session) -> None:
    recipe = import_raw_recipe(
        session, make_raw(metadata_raw=MetadataRaw(
            meal_hints=["obed"], total_min_raw="20", active_min_raw="30",
        )), resolve_ok,
    )
    assert recipe.status == "needs_review"
    assert recipe.metadata.active_min is None
    assert any("active_min" in issue for issue in recipe.issues)


@pytest.mark.parametrize(
    ("source_unit", "quantity", "unit", "converted"),
    [("кг", "2", "g", "2000"), (" KG ", "0,25", "g", "250"),
     ("л", "1.5", "ml", "1500"), ("шт.", "2", "pcs", "2")],
)
def test_jsonl_converts_known_units(session, tmp_path, source_unit, quantity, unit, converted):
    from app.services.recipes.service import CatalogService
    from tests.factories import make_ingredient

    catalog = CatalogService(session)
    ingredient = catalog.add_ingredient(make_ingredient(name="свёкла"))
    raw = make_raw(ingredients_raw=[
        IngredientRaw(name="свёкла", quantity_text=quantity, unit_text=source_unit),
    ])
    path = tmp_path / "units.jsonl"
    path.write_text(raw.model_dump_json(), encoding="utf-8")
    assert import_jsonl(session, path)["imported"] == 1
    item = catalog.list_recipes()[0].ingredients[0]
    assert (item.ingredient_id, item.unit, item.quantity) == (ingredient.id, unit, Decimal(converted))


@pytest.mark.parametrize("source_unit", ["ведро", None, ""])
def test_jsonl_unknown_unit_stays_unmapped_for_review(session, tmp_path, source_unit):
    from app.services.recipes.service import CatalogService
    from tests.factories import make_ingredient

    catalog = CatalogService(session)
    catalog.add_ingredient(make_ingredient(name="свёкла", unit="g"))
    raw = make_raw(ingredients_raw=[
        IngredientRaw(name="свёкла", quantity_text="2", unit_text=source_unit),
    ])
    path = tmp_path / "unknown.jsonl"
    path.write_text(raw.model_dump_json(), encoding="utf-8")
    assert import_jsonl(session, path)["imported"] == 1
    recipe = catalog.list_recipes()[0]
    assert recipe.status == "needs_review"
    assert recipe.ingredients == []
    assert any("неизвестная единица" in issue for issue in recipe.issues)
    with pytest.raises(ValueError, match="неизвестная единица"):
        catalog.approve_recipe(recipe.id)


def test_jsonl_does_not_invent_density_or_piece_mass(session, tmp_path):
    """Импорт без явной граммовки не подставляет density=1/граммы штуки. (synthetic)"""
    from app.services.recipes.service import CatalogService
    from tests.factories import make_ingredient

    catalog = CatalogService(session)
    catalog.add_ingredient(make_ingredient(name="свёкла", unit="g"))
    raw = make_raw(ingredients_raw=[
        IngredientRaw(name="свёкла", quantity_text="2", unit_text="шт."),
    ])
    path = tmp_path / "no-coeff.jsonl"
    path.write_text(raw.model_dump_json(), encoding="utf-8")
    assert import_jsonl(session, path)["imported"] == 1
    ingredient = catalog.list_ingredients()[0]
    assert ingredient.density_g_per_ml is None
    assert ingredient.grams_per_piece is None


def test_jsonl_uses_explicit_source_grams_only(session, tmp_path):
    """Явная граммовка «1 шт. = 210 г» даёт массу штуки, а не догадку. (synthetic)"""
    from app.services.recipes.service import CatalogService
    from tests.factories import make_ingredient

    catalog = CatalogService(session)
    catalog.add_ingredient(make_ingredient(name="баклажан", unit="pcs"))
    raw = make_raw(ingredients_raw=[
        IngredientRaw(
            name="баклажан", quantity_text="1", unit_text="шт.",
            grams_equivalent_text="210", original_display="Баклажан 1 шт. = 210 г",
        ),
    ])
    path = tmp_path / "explicit.jsonl"
    path.write_text(raw.model_dump_json(), encoding="utf-8")
    assert import_jsonl(session, path)["imported"] == 1
    ingredient = catalog.list_ingredients()[0]
    assert ingredient.grams_per_piece == Decimal("210")
    assert ingredient.density_g_per_ml is None
    assert ingredient.source_notes is not None
    assert "источника" in ingredient.source_notes


def test_jsonl_does_not_override_existing_coefficients(session, tmp_path):
    """Уже заданные в справочнике коэффициенты импорт не перезаписывает. (synthetic)"""
    from app.services.recipes.service import CatalogService
    from tests.factories import make_ingredient

    catalog = CatalogService(session)
    catalog.add_ingredient(make_ingredient(
        name="баклажан", unit="pcs", grams_per_piece=Decimal("150"),
    ))
    raw = make_raw(ingredients_raw=[
        IngredientRaw(
            name="баклажан", quantity_text="1", unit_text="шт.",
            grams_equivalent_text="210", original_display="1 шт. = 210 г",
        ),
    ])
    path = tmp_path / "keep.jsonl"
    path.write_text(raw.model_dump_json(), encoding="utf-8")
    assert import_jsonl(session, path)["imported"] == 1
    assert catalog.list_ingredients()[0].grams_per_piece == Decimal("150")


def test_import_normalizes_steps_units_and_editorial_notes(session: Session) -> None:
    """°F→°C, кварты→литры и чистка редакторских ремарок при импорте (P2-11). (synthetic)"""
    raw = make_raw(steps_raw=[
        "Разогрейте духовку до 375 °F. Ненормированная щепотка корицы редакторски исключена.",
        "Переложите в форму вместимостью 2 американские кварты.",
        "Обжарьте фарш; слейте жир. Ориентир источника для электрической сковороды — 350 °F.",
    ])
    recipe = import_raw_recipe(session, raw, resolve_ok)
    assert recipe.steps[0] == "Разогрейте духовку до 191\u00a0°C."
    assert "примерно 1,9 (литра)" in recipe.steps[1]
    assert recipe.steps[2] == "Обжарьте фарш; слейте жир."
    assert all("°F" not in step for step in recipe.steps)
    assert all("редакторски" not in step for step in recipe.steps)
    assert not any("абсолютное количество" in issue for issue in recipe.issues)
    assert recipe.status == "raw"


@pytest.mark.parametrize("conflict", ["alias", "name"])
def test_jsonl_ambiguous_alias_requires_review(session, tmp_path, conflict):
    from app.services.recipes.service import CatalogService
    from tests.factories import make_ingredient

    catalog = CatalogService(session)
    catalog.add_ingredient(make_ingredient(id=0, name="свёкла", aliases=["Общий продукт"]))
    catalog.add_ingredient(make_ingredient(
        id=0, name="Общий продукт" if conflict == "name" else "репа", aliases=["общий продукт"],
    ))
    raw = make_raw(ingredients_raw=[
        IngredientRaw(name=" ОБЩИЙ ПРОДУКТ ", quantity_text="2", unit_text="кг"),
    ])
    path = tmp_path / "ambiguous.jsonl"
    path.write_text(raw.model_dump_json(), encoding="utf-8")
    assert import_jsonl(session, path)["imported"] == 1
    recipe = catalog.list_recipes()[0]
    assert recipe.status == "needs_review"
    assert recipe.ingredients == []
    assert any("неоднозначный" in issue for issue in recipe.issues)
    with pytest.raises(ValueError, match="неоднозначный"):
        catalog.approve_recipe(recipe.id)
