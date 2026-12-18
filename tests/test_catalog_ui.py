"""P1-03: /catalog — лёгкая заглушка в user-режиме, пагинация/сжатие/DOM в admin-режиме."""
from __future__ import annotations

from decimal import Decimal
from typing import Any, cast

from fastapi import FastAPI
from fastapi.testclient import TestClient
from sqlalchemy.orm import Session, sessionmaker

from app.db.session import session_scope
from app.services.contracts import Ingredient, Recipe, RecipeIngredient, SourceRef
from app.services.recipes.service import CatalogService
from tests.test_web import client as client
from tests.test_web import factory, post


def _seed(client: TestClient, recipes: int = 0, ingredients: int = 0) -> None:
    with session_scope(factory(client)) as session:
        catalog = CatalogService(session)
        for index in range(ingredients):
            catalog.add_ingredient(Ingredient(
                id=0, name=f"Продукт {index:03d}", unit="g", department="бакалея",
                composition_reviewed=True,
            ))
        template = catalog.list_recipes()[0] if recipes and catalog.list_recipes() else None
        for index in range(recipes):
            source = SourceRef(name="manual", source_id=f"catalog-ui-{index:03d}")
            payload: dict[str, Any] = {
                "id": 0, "revision": 1, "status": "needs_review",
                "title_ru": f"Блюдо {index:03d}",
                "source": source.model_dump(),
                "steps": ["Приготовьте по инструкции."],
                "base_servings": "2",
                "nutrition": {"per_portion": {"kcal": "420"}},
            }
            if template is not None and template.ingredients:
                payload["ingredients"] = [
                    RecipeIngredient(
                        ingredient_id=template.ingredients[0].ingredient_id,
                        quantity=Decimal("100"), unit="g",
                    ).model_dump(),
                ]
            catalog.add_recipe(Recipe.model_validate(payload))


def _admin(client: TestClient) -> None:
    client.cookies.set("mp_mode", "admin")


def _user(client: TestClient) -> None:
    client.cookies.delete("mp_mode")


def test_catalog_user_mode_is_light_stub_without_catalog_link(client: TestClient) -> None:
    _seed(client, recipes=25, ingredients=25)
    _user(client)
    response = client.get("/catalog")
    assert response.status_code == 200
    body = response.text
    assert len(body.encode("utf-8")) < 10_000
    assert "раздел администратора" in body
    assert "<datalist" not in body and "<textarea" not in body
    assert body.count("<details") == 0
    assert "Блюдо " not in body and "Продукт 0" not in body
    assert 'href="/catalog"' not in body  # ссылки «Каталог» нет ни в шапке, ни в тексте


def test_catalog_admin_mode_paginates_and_searches(client: TestClient) -> None:
    _seed(client, recipes=25)
    _admin(client)
    try:
        first = client.get("/catalog?kind=recipe")
        assert first.status_code == 200
        assert first.text.count("<details") == 20
        assert "Показано 1–20 из 25" in first.text
        assert "offset=20" in first.text
        assert "Блюдо 000" in first.text and "Блюдо 024" not in first.text
        second = client.get("/catalog?kind=recipe&offset=20")
        assert second.status_code == 200
        assert "Показано 21–25 из 25" in second.text
        assert "Блюдо 024" in second.text and "Блюдо 000" not in second.text
        assert 'href="/catalog?kind=recipe">← Назад' in second.text
        found = client.get("/catalog", params={"kind": "recipe", "q": "024"})
        assert found.status_code == 200
        assert "Блюдо 024" in found.text and "Блюдо 023" not in found.text
        assert "Показано 1–1 из 1" in found.text
        missing = client.get("/catalog", params={"kind": "recipe", "q": "нет-такого"})
        assert missing.status_code == 200 and "ничего не найдено" in missing.text
    finally:
        _user(client)


def test_catalog_admin_form_uses_single_datalist_and_no_ingredient_select(client: TestClient) -> None:
    _seed(client, recipes=1, ingredients=30)
    _admin(client)
    try:
        listing = client.get("/catalog?kind=recipe")
        assert listing.status_code == 200
        assert "<datalist" not in listing.text and "<textarea" not in listing.text
        assert listing.text.count("<select") == 0
        recipe_id = _first_recipe_id(client)
        edit = client.get("/catalog", params={"kind": "recipe", "edit": f"recipe:{recipe_id}"})
        assert edit.status_code == 200
        body = edit.text
        assert body.count("<datalist") == 1
        assert 'list="ingredient-options"' in body
        assert '<select name="ingredient_id"' not in body
        # Единственный <select> в форме — единица измерения строки ингредиента.
        assert body.count("<select") == body.count('name="unit"')
        assert body.count("<option") < 200
    finally:
        _user(client)


def test_catalog_admin_response_is_gzipped(client: TestClient) -> None:
    _seed(client, recipes=25)
    _admin(client)
    try:
        plain = client.get("/catalog?kind=recipe", headers={"Accept-Encoding": "identity"})
        assert plain.status_code == 200 and "content-encoding" not in plain.headers
        packed = client.get("/catalog?kind=recipe", headers={"Accept-Encoding": "gzip"})
        assert packed.status_code == 200
        assert packed.headers.get("content-encoding") == "gzip"
    finally:
        _user(client)


def test_error_page_has_no_javascript_and_catalog_only_for_admin(client: TestClient) -> None:
    response = client.get("/unknown-route", follow_redirects=False)
    assert response.status_code == 404
    body = response.text
    assert "javascript:" not in body
    assert 'href="/start"' in body and 'href="/recipes"' in body
    assert 'href="/catalog"' not in body
    _admin(client)
    try:
        admin_body = client.get("/unknown-route", follow_redirects=False).text
        assert 'href="/catalog"' in admin_body
    finally:
        _user(client)


def test_catalog_recipe_form_accepts_ingredient_name_and_rejects_unknown(client: TestClient) -> None:
    _seed(client, recipes=0, ingredients=1)
    _admin(client)
    try:
        form = {
            "editor": "simple", "title_ru": "Салат из моркови",
            "description": "Простой салат", "steps": "Натрите морковь.",
            "ingredient_id": "Продукт 000", "quantity": "150", "unit": "g",
            "base_servings": "2", "kcal": "120", "action": "save",
        }
        assert post(client, "/catalog/recipe", form).status_code == 303
        with session_scope(factory(client)) as session:
            recipes = CatalogService(session).list_recipes()
        assert len(recipes) == 1 and recipes[0].ingredients[0].ingredient_id == 1

        form["title_ru"] = "Неизвестный продукт"
        form["ingredient_id"] = "Такого продукта нет"
        response = post(client, "/catalog/recipe", form)
        assert response.status_code == 400
        assert "не найден в справочнике" in response.text
    finally:
        _user(client)


def test_catalog_save_redirects_to_same_kind(client: TestClient) -> None:
    ingredient = Ingredient(id=0, name="Капуста", unit="g", department="овощи-фрукты")
    _admin(client)
    try:
        response = post(client, "/catalog/ingredient", {"document": ingredient.model_dump_json()})
        assert response.status_code == 303
        assert response.headers["location"] == "/catalog?kind=ingredient"
    finally:
        _user(client)


def _first_recipe_id(client: TestClient) -> int:
    session_factory = cast(sessionmaker[Session], cast(FastAPI, client.app).state.session_factory)
    with session_scope(session_factory) as session:
        return CatalogService(session).list_recipes()[0].id
