"""Карточка и список рецептов показывают аллергены, диету и статус состава (P0-05)."""
from __future__ import annotations

from collections.abc import Iterator
from datetime import UTC, datetime
from decimal import Decimal
from pathlib import Path
from typing import cast

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from sqlalchemy.orm import Session, sessionmaker

from app import main
from app.config import DEFAULTS, Settings
from app.db.models import PlanRow, WeekRequestRow
from app.db.session import session_scope
from app.services.contracts import (
    Ingredient,
    Recipe,
    RecipeIngredient,
    RecipeMetadata,
    RecipeNutrition,
    SourceRef,
)
from app.services.recipes.service import CatalogService
from app.web.routes import pages
from tests.factories import make_ingredient, make_plan, make_request


@pytest.fixture()
def client(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Iterator[TestClient]:
    values = dict(DEFAULTS)
    for key in ("db_path", "backup_dir", "log_dir", "out_dir", "raw_dir", "imports_dir", "seed_dir",
                "source_checks_dir", "vkusvill_dir"):
        values[key] = str(tmp_path / ("web.db" if key == "db_path" else key))
    settings = Settings(values=values)
    monkeypatch.setattr(main, "load_settings", lambda: settings)
    monkeypatch.setattr(pages, "load_settings", lambda: settings)
    monkeypatch.setattr(main, "setup_native_libs", lambda settings: None)
    with TestClient(main.app, base_url="http://127.0.0.1", client=("127.0.0.1", 50000)) as http:
        assert http.get("/").status_code == 200
        yield http


def factory(client: TestClient) -> sessionmaker[Session]:
    return cast(sessionmaker[Session], cast(FastAPI, client.app).state.session_factory)


def _ingredient(client: TestClient, name: str, **over: object) -> int:
    with session_scope(factory(client)) as session:
        stored = CatalogService(session).add_ingredient(make_ingredient(
            id=0, name=name, **over,
        ))
        return stored.id


def _recipe(
    client: TestClient, title: str, ingredient_ids: list[int],
    allergens: list[str] | None = None, diet_tags: list[str] | None = None,
    steps: list[str] | None = None,
) -> int:
    with session_scope(factory(client)) as session:
        recipe = CatalogService(session).add_recipe(Recipe(
            id=0, revision=1, status="approved", title_ru=title,
            source=SourceRef(name="manual", source_id=f"p0-05-{title}"),
            ingredients=[
                RecipeIngredient(ingredient_id=value, quantity=Decimal(200), unit="g")
                for value in ingredient_ids
            ],
            steps=steps if steps is not None else ["Смешайте и подавайте."],
            base_servings=Decimal("2"),
            nutrition=RecipeNutrition(
                per_100g={"kcal": Decimal(100)},
                per_portion={"kcal": Decimal(200)},
                precision="manual",
            ),
            metadata=RecipeMetadata(
                primary_meal="zavtrak", meal_types=["zavtrak"], total_min=15,
                allergens=allergens or [], diet_tags=diet_tags or [],
            ),
        ))
        return recipe.id


def test_recipe_page_shows_allergens_diet_and_reviewed_status(client: TestClient) -> None:
    milk_id = _ingredient(client, "Молоко", allergens=["milk"], composition_reviewed=True)
    recipe_id = _recipe(
        client, "Омлет с молоком", [milk_id],
        allergens=["milk"], diet_tags=["vegetarian"],
    )
    page = client.get(f"/recipes/{recipe_id}")
    assert page.status_code == 200
    assert "Состав и ограничения" in page.text
    assert "Аллергены:</strong> молоко." in page.text
    assert "Диета:</strong> вегетарианская." in page.text
    # Маршрут `/recipes/{id}` передаёт состав ингредиентов: проверенный состав
    # не даёт предупреждения о неполной проверке.
    assert "Состав ингредиентов проверен." in page.text
    assert "Состав проверен не полностью" not in page.text


def test_composition_block_unions_metadata_and_ingredient_allergens() -> None:
    recipe = Recipe(
        id=1, status="approved", title_ru="Овсянка с миндалём",
        ingredients=[RecipeIngredient(ingredient_id=7, quantity=Decimal(50), unit="g")],
        metadata=RecipeMetadata(allergens=["milk"], diet_tags=["vegan"]),
    )
    ingredients = {
        7: Ingredient(
            id=7, name="Миндаль", unit="g", department="бакалея",
            allergens=["tree_nuts", "milk"], composition_reviewed=True,
        ),
    }
    html = pages.templates.env.get_template("recipe_content.html").module.composition_block(
        recipe, ingredients,
    )
    assert "Аллергены:</strong> молоко, орехи." in html
    assert "Диета:</strong> веганская." in html
    assert "Состав ингредиентов проверен." in html
    assert "Состав проверен не полностью" not in html
    from_list = pages.templates.env.get_template("recipe_content.html").module.composition_block(
        recipe, list(ingredients.values()),
    )
    assert "Аллергены:</strong> молоко, орехи." in from_list
    assert "Состав ингредиентов проверен." in from_list


def test_composition_block_warns_for_unreviewed_ingredient() -> None:
    recipe = Recipe(
        id=1, status="approved", title_ru="Овсянка",
        ingredients=[RecipeIngredient(ingredient_id=7, quantity=Decimal(50), unit="g")],
        metadata=RecipeMetadata(),
    )
    ingredients = {
        7: Ingredient(id=7, name="Соус", unit="g", department="бакалея",
                      allergens=["soy"], composition_reviewed=False),
    }
    html = pages.templates.env.get_template("recipe_content.html").module.composition_block(
        recipe, ingredients,
    )
    assert "Аллергены:</strong> соя." in html
    assert "Состав проверен не полностью" in html
    assert 'role="status"' in html


def test_recipe_page_warns_when_composition_not_reviewed(client: TestClient) -> None:
    # В списке `/recipes/{id}` ингредиенты, известные каталогу, маршрут сейчас
    # не передаёт — поэтому карточка честно предупреждает о непроверенном составе.
    raw_id = _ingredient(client, "Соус", allergens=["milk"], composition_reviewed=False)
    recipe_id = _recipe(client, "Блюдо с соусом", [raw_id], allergens=["milk"])
    page = client.get(f"/recipes/{recipe_id}")
    assert page.status_code == 200
    assert "Состав проверен не полностью" in page.text
    assert 'role="alert"' in page.text
    assert "Проверяйте упаковку" in page.text


def test_recipe_without_ingredients_warns_about_composition(client: TestClient) -> None:
    recipe_id = _recipe(client, "Пустая карточка", [])
    page = client.get(f"/recipes/{recipe_id}")
    assert page.status_code == 200
    assert "Состав проверен не полностью" in page.text


def test_recipes_list_shows_badges_and_no_photo_note(client: TestClient) -> None:
    milk_id = _ingredient(client, "Молоко", allergens=["milk"], composition_reviewed=False)
    recipe_id = _recipe(
        client, "Каша с молоком", [milk_id], allergens=["milk"], diet_tags=["vegetarian"],
    )
    page = client.get("/recipes")
    assert page.status_code == 200
    card = page.text.split(f'id="recipe-{recipe_id}"', 1)[1].split("</article>", 1)[0]
    assert "Аллергены: молоко" in card
    assert "Диета: вегетарианская" in card
    assert "Фото нет" in card


def test_composition_badges_marks_unreviewed_composition() -> None:
    recipe = Recipe(
        id=1, status="approved", title_ru="Каша",
        ingredients=[RecipeIngredient(ingredient_id=7, quantity=Decimal(50), unit="g")],
        metadata=RecipeMetadata(allergens=["milk"], diet_tags=["vegetarian"]),
    )
    ingredients = {
        7: Ingredient(id=7, name="Молоко", unit="g", department="молочные",
                      allergens=["milk"], composition_reviewed=False),
    }
    template = pages.templates.env.get_template("recipe_content.html").module
    html = template.composition_badges(recipe, ingredients)
    assert "Аллергены: молоко" in html
    assert "Диета: вегетарианская" in html
    assert "Состав не подтверждён" in html
    reviewed = template.composition_badges(recipe, {
        7: Ingredient(id=7, name="Молоко", unit="g", department="молочные",
                      allergens=["milk"], composition_reviewed=True),
    })
    assert "Состав не подтверждён" not in reviewed


def _save_plan_with_snapshot(
    client: TestClient, *, allergen: str | None, reviewed: bool = True,
) -> int:
    plan = make_plan(make_request(allergen_exclusions=["eggs"])).model_copy(deep=True)
    ingredient: Ingredient = make_ingredient(
        id=1, name="Овсянка", allergens=["milk"] if allergen else [],
        composition_reviewed=reviewed,
    )
    plan.recipe_snapshots[0].ingredients = {1: ingredient}
    plan.recipe_snapshots[0].recipe.metadata.allergens = []
    with session_scope(factory(client)) as session:
        request_row = WeekRequestRow(
            week_key=plan.week_key, version=1,
            document_json=plan.request_snapshot.model_dump_json(),
            updated_at=datetime.now(UTC).isoformat(),
        )
        session.add(request_row)
        session.flush()
        row = PlanRow(
            week_request_id=request_row.id, request_version=1, revision=1,
            state="accepted", is_active=1, snapshot_json=plan.model_dump_json(),
            created_at=datetime.now(UTC).isoformat(),
        )
        session.add(row)
        session.flush()
        return row.id


def test_menu_slot_notes_allergen_outside_restrictions(client: TestClient) -> None:
    plan_id = _save_plan_with_snapshot(client, allergen="milk")
    page = client.get(f"/plan?id={plan_id}")
    assert page.status_code == 200
    assert "Содержит аллергены вне ваших ограничений: молоко" in page.text
    assert "Состав проверен не полностью" not in page.text.split("Ингредиенты и пошаговый рецепт")[0]


def test_menu_slot_notes_unreviewed_composition_under_restrictions(client: TestClient) -> None:
    plan_id = _save_plan_with_snapshot(client, allergen=None, reviewed=False)
    page = client.get(f"/plan?id={plan_id}")
    assert page.status_code == 200
    assert "Состав проверен не полностью — проверяйте упаковку." in page.text
