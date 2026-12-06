"""Раздача фото рецепта и показ в меню (отдельно от tests/test_web.py)."""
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
    RecipeImage,
    RecipeIngredient,
    RecipeMetadata,
    RecipeNutrition,
    SourceRef,
)
from app.services.recipes.service import CatalogService
from app.web.routes import pages
from tests.factories import make_plan


@pytest.fixture()
def client(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Iterator[TestClient]:
    values = dict(DEFAULTS)
    for key in ("db_path", "backup_dir", "log_dir", "out_dir", "raw_dir", "imports_dir",
                "seed_dir", "source_checks_dir", "vkusvill_dir"):
        values[key] = str(tmp_path / ("web.db" if key == "db_path" else key))
    settings = Settings(values=values)
    monkeypatch.setattr(main, "load_settings", lambda: settings)
    monkeypatch.setattr(pages, "load_settings", lambda: settings)
    monkeypatch.setattr(main, "setup_native_libs", lambda settings: None)
    with TestClient(main.app, base_url="http://127.0.0.1",
                    client=("127.0.0.1", 50000)) as http:
        assert http.get("/").status_code == 200
        yield http


def factory(client: TestClient) -> sessionmaker[Session]:
    return cast(sessionmaker[Session], cast(FastAPI, client.app).state.session_factory)


def _add_recipe(client: TestClient, image: RecipeImage | None, title: str = "Стир-фрай") -> int:
    with session_scope(factory(client)) as session:
        catalog = CatalogService(session)
        ingredient = catalog.add_ingredient(Ingredient(
            id=0, name=f"Креветки {title}", unit="g", department="прочее",
        ))
        recipe = catalog.add_recipe(Recipe(
            id=0, revision=1, status="approved", title_ru=title, image=image,
            source=SourceRef(name="vkusvill", source_id=f"id-{title}"),
            ingredients=[RecipeIngredient(ingredient_id=ingredient.id,
                                          quantity=Decimal(200), unit="g")],
            steps=["Обжарьте."], base_servings=Decimal(2),
            nutrition=RecipeNutrition(
                per_100g={"kcal": Decimal(100)},
                per_portion={"kcal": Decimal(200)}, precision="estimated"),
            metadata=RecipeMetadata(meal_types=[]),
        ))
        return recipe.id


def test_serves_existing_image(client: TestClient) -> None:
    settings = pages.load_settings()
    images = settings.path("vkusvill_dir") / "images"
    images.mkdir(parents=True, exist_ok=True)
    (images / "dish.jpg").write_bytes(b"\xff\xd8\xff\xe0test")
    recipe_id = _add_recipe(client, RecipeImage(
        source_url="https://vkusvill.ru/dish.jpg",
        local_path=str(images / "dish.jpg"), alt="Блюдо",
    ))
    response = client.get(f"/recipe-image/{recipe_id}")
    assert response.status_code == 200
    assert response.headers["content-type"] == "image/jpeg"
    assert response.content.startswith(b"\xff\xd8\xff")


def test_missing_image_field_returns_404(client: TestClient) -> None:
    recipe_id = _add_recipe(client, None, "Без фото")
    assert client.get(f"/recipe-image/{recipe_id}").status_code == 404


def test_unknown_recipe_returns_404(client: TestClient) -> None:
    assert client.get("/recipe-image/9999").status_code == 404


def test_path_traversal_blocked(client: TestClient, tmp_path: Path) -> None:
    secret = tmp_path / "secret.txt"
    secret.write_text("не отдавать", encoding="utf-8")
    images = pages.load_settings().path("vkusvill_dir") / "images"
    images.mkdir(parents=True, exist_ok=True)
    recipe_id = _add_recipe(client, RecipeImage(local_path=str(secret)))
    assert client.get(f"/recipe-image/{recipe_id}").status_code == 404


def test_missing_file_returns_404(client: TestClient) -> None:
    images = pages.load_settings().path("vkusvill_dir") / "images"
    recipe_id = _add_recipe(client, RecipeImage(local_path=str(images / "gone.jpg")))
    assert client.get(f"/recipe-image/{recipe_id}").status_code == 404


def test_relative_path_is_resolved_against_vkusvill_dir(client: TestClient) -> None:
    """Импортёр пишет `images/<slug>.jpg` относительно vkusvill_dir, не от cwd."""
    images = pages.load_settings().path("vkusvill_dir") / "images"
    images.mkdir(parents=True, exist_ok=True)
    (images / "relative.jpg").write_bytes(b"\xff\xd8\xff\xe0test")
    recipe_id = _add_recipe(client, RecipeImage(local_path="images/relative.jpg"))
    response = client.get(f"/recipe-image/{recipe_id}")
    assert response.status_code == 200
    assert response.content.startswith(b"\xff\xd8\xff")


@pytest.mark.parametrize("stored", ["../secret.txt", "images/../../secret.txt"])
def test_relative_traversal_blocked(client: TestClient, stored: str) -> None:
    root = pages.load_settings().path("vkusvill_dir")
    root.mkdir(parents=True, exist_ok=True)
    (root / "secret.txt").write_text("не отдавать", encoding="utf-8")
    recipe_id = _add_recipe(client, RecipeImage(local_path=stored))
    assert client.get(f"/recipe-image/{recipe_id}").status_code == 404


def _save_active_plan(client: TestClient, image: RecipeImage) -> int:
    plan = make_plan().model_copy(deep=True)
    plan.recipe_snapshots[0].recipe.image = image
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


def test_menu_shows_photo_when_recipe_has_image(client: TestClient) -> None:
    images = pages.load_settings().path("vkusvill_dir") / "images"
    images.mkdir(parents=True, exist_ok=True)
    (images / "menu.jpg").write_bytes(b"\xff\xd8\xff\xe0test")
    plan_id = _save_active_plan(client, RecipeImage(
        source_url="https://vkusvill.ru/menu.jpg",
        local_path="images/menu.jpg", alt="Каша овсяная",
    ))
    page = client.get(f"/plan?id={plan_id}")
    assert page.status_code == 200
    assert b"/recipe-image/" in page.content
    assert b'class="meal-photo"' in page.content
    assert 'alt="Каша овсяная"'.encode() in page.content


def test_menu_without_image_has_no_photo(client: TestClient) -> None:
    plan_id = _save_active_plan(client, RecipeImage(source_url="https://vkusvill.ru/x.jpg"))
    page = client.get(f"/plan?id={plan_id}")
    assert page.status_code == 200
    assert b'class="meal-photo"' not in page.content
