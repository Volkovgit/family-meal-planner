"""Теги рецептов, форма каталога и страницы списка/карточки рецепта (спека 2026-12-07).

Проверяем нормализацию тегов, сохранение фото и тегов через простую форму
каталога и рендер страниц `/recipes` и `/recipes/{id}`.
"""
from __future__ import annotations

from collections.abc import Iterator
from pathlib import Path
from typing import Any, cast
from urllib.parse import urlencode

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from sqlalchemy.orm import Session, sessionmaker

from app import main
from app.config import DEFAULTS, Settings
from app.db.session import session_scope
from app.services.contracts import Ingredient
from app.services.recipes.service import CatalogService
from app.services.recipes.tags import normalize_tag, normalize_tags, tag_label
from app.web.routes import pages

Fields = dict[str, str | list[str]]


def test_tag_normalization() -> None:
    assert normalize_tag("Жарка") == "жарка"
    assert normalize_tag(" жарка ") == "жарка"
    assert normalize_tag("жарить") == "жарка"
    assert normalize_tag("запечённые") == normalize_tag("запеченные") == "запечённые"
    assert normalize_tag("Тушеные") == "тушёные"
    assert normalize_tags("Завтрак, варка, Завтрак") == ["завтрак", "варка"]
    assert tag_label("жарка") == "Жарка"


@pytest.fixture()
def client(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Iterator[TestClient]:
    values = dict(DEFAULTS)
    for key in ("db_path", "backup_dir", "log_dir", "out_dir", "raw_dir", "imports_dir", "seed_dir",
                "source_checks_dir"):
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


def post(client: TestClient, path: str, data: Fields) -> Any:
    values: Fields = {"csrf_token": client.cookies.get("mp_csrf", ""), **data}
    return client.post(path, content=urlencode(values, doseq=True),
                       headers={"Content-Type": "application/x-www-form-urlencoded"},
                       follow_redirects=False)


def _ingredient_id(client: TestClient) -> int:
    with session_scope(factory(client)) as session:
        catalog = CatalogService(session)
        ingredient = catalog.add_ingredient(Ingredient(
            id=0, name="Морковь", unit="g", department="овощи-фрукты", composition_reviewed=True,
        ))
        return ingredient.id


def _recipe_form(ingredient_id: int, **overrides: str) -> Fields:
    data: Fields = {
        "editor": "simple", "title_ru": "Морковный салат",
        "description": "Простой салат", "steps": "Натрите морковь.\nПеремешайте.",
        "ingredient_id": str(ingredient_id), "quantity": "200", "unit": "g",
        "base_servings": "2", "kcal": "90",
    }
    data.update(overrides)
    return data


def test_recipe_form_saves_image_and_tags(client: TestClient) -> None:
    ingredient_id = _ingredient_id(client)
    assert post(client, "/catalog/recipe", _recipe_form(
        ingredient_id, image_url="https://example.com/a.jpg", tags="Завтрак, варка",
        action="approve",
    )).status_code == 303
    with session_scope(factory(client)) as session:
        recipes = CatalogService(session).list_recipes(status="approved")
    assert len(recipes) == 1
    recipe = recipes[0]
    assert recipe.image is not None
    assert recipe.image.source_url == "https://example.com/a.jpg"
    assert recipe.metadata.tags == ["завтрак", "варка"]


def test_recipes_page_lists_approved_with_tags(client: TestClient) -> None:
    ingredient_id = _ingredient_id(client)
    assert post(client, "/catalog/recipe", _recipe_form(
        ingredient_id, tags="завтрак, варка", action="approve",
    )).status_code == 303
    response = client.get("/recipes")
    assert response.status_code == 200
    assert "Морковный салат" in response.text


def test_recipe_page_renders_steps_and_ingredients(client: TestClient) -> None:
    ingredient_id = _ingredient_id(client)
    assert post(client, "/catalog/recipe", _recipe_form(ingredient_id, action="approve")).status_code == 303
    with session_scope(factory(client)) as session:
        recipe = CatalogService(session).list_recipes(status="approved")[0]
    response = client.get(f"/recipes/{recipe.id}")
    assert response.status_code == 200
    assert "Натрите морковь." in response.text
    assert "Морковь" in response.text


def test_recipe_without_image_and_tags_renders(client: TestClient) -> None:
    ingredient_id = _ingredient_id(client)
    assert post(client, "/catalog/recipe", _recipe_form(ingredient_id, action="approve")).status_code == 303
    with session_scope(factory(client)) as session:
        recipe = CatalogService(session).list_recipes(status="approved")[0]
    response = client.get(f"/recipes/{recipe.id}")
    assert response.status_code == 200
    assert "Морковный салат" in response.text


def test_recipe_page_unknown_id_is_404(client: TestClient) -> None:
    assert client.get("/recipes/999").status_code == 404
