"""P2-12: подтверждение сброса оценок и жалобы на состав рецепта.

Офлайн, временная SQLite через фикстуры `conftest.py` и `TestClient`.
Проверяются: страница подтверждения сброса без поломки POST `/feedback/reset`,
сохранение жалобы в `recipe_reports` с CSRF, видимость жалоб только админу
(`mp_mode=admin`) и наличие формы рядом с честной оговоркой о составе.
"""
from __future__ import annotations

from collections.abc import Iterator
from decimal import Decimal
from pathlib import Path
from typing import cast
from urllib.parse import urlencode

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from sqlalchemy import select
from sqlalchemy.orm import Session, sessionmaker

from app import main
from app.config import DEFAULTS, Settings
from app.db.models import RecipeFeedbackRow, RecipeReportRow
from app.db.session import session_scope
from app.services.contracts import (
    Recipe,
    RecipeIngredient,
    RecipeMetadata,
    RecipeNutrition,
    SourceRef,
)
from app.services.feedback import FeedbackService
from app.services.recipes.service import CatalogService
from app.web.routes import pages
from tests.factories import make_ingredient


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
        assert http.get("/recipes").status_code == 200
        yield http


def factory(client: TestClient) -> sessionmaker[Session]:
    return cast(sessionmaker[Session], cast(FastAPI, client.app).state.session_factory)


def _post(client: TestClient, path: str, data: dict[str, str]):
    values = {"csrf_token": client.cookies.get("mp_csrf", ""), **data}
    return client.post(
        path, content=urlencode(values),
        headers={"Content-Type": "application/x-www-form-urlencoded"},
        follow_redirects=False,
    )


def _seed_recipe(client: TestClient, title: str = "Каша с молоком") -> int:
    with session_scope(factory(client)) as session:
        catalog = CatalogService(session)
        ingredient = catalog.add_ingredient(make_ingredient(
            id=0, name=f"Продукт: {title}", allergens=["milk"], composition_reviewed=False,
        ))
        recipe = catalog.add_recipe(Recipe(
            id=0, revision=1, status="approved", title_ru=title,
            source=SourceRef(name="manual", source_id=f"p2-12-{title}"),
            ingredients=[RecipeIngredient(
                ingredient_id=ingredient.id, quantity=Decimal(200), unit="g",
            )],
            steps=["Смешайте и подавайте."],
            base_servings=Decimal("2"),
            nutrition=RecipeNutrition(
                per_100g={"kcal": Decimal(100)},
                per_portion={"kcal": Decimal(200)},
                precision="manual",
            ),
            metadata=RecipeMetadata(
                primary_meal="zavtrak", meal_types=["zavtrak"], total_min=15,
                allergens=["milk"],
            ),
        ))
        return recipe.id


def test_feedback_service_saves_and_lists_reports(session: Session) -> None:
    catalog = CatalogService(session)
    catalog.add_ingredient(make_ingredient())
    recipe = catalog.add_recipe(Recipe(
        id=0, status="approved", title_ru="Овсянка",
        source=SourceRef(name="manual", source_id="p2-12-service"),
        ingredients=[RecipeIngredient(
            ingredient_id=catalog.list_ingredients()[0].id, quantity=Decimal(50), unit="g",
        )],
    ))
    service = FeedbackService(session)
    created = service.add_report("session-a", recipe.id, "  В составе есть молоко  ")
    assert created.text == "В составе есть молоко"
    assert created.recipe_title == "Овсянка"
    assert created.status == "new"
    reports = service.list_reports()
    assert [(item.id, item.recipe_id, item.text) for item in reports] == [
        (created.id, recipe.id, "В составе есть молоко"),
    ]
    assert service.reports_count() == 1

    with pytest.raises(ValueError, match="Опишите"):
        service.add_report("session-a", recipe.id, "   ")
    with pytest.raises(ValueError, match="длинное"):
        service.add_report("session-a", recipe.id, "а" * 2001)
    with pytest.raises(LookupError):
        service.add_report("session-a", 999, "нет такого рецепта")


def test_reset_requires_confirmation_page_and_keeps_post(client: TestClient) -> None:
    recipe_id = _seed_recipe(client)
    feedback = client.get("/feedback")
    assert feedback.status_code == 200
    assert 'href="/feedback/reset-confirm"' in feedback.text
    assert _post(client, "/feedback/vote", {
        "recipe_id": str(recipe_id), "verdict": "like",
    }).status_code == 303

    # GET страницы подтверждения сам по себе оценки не трогает.
    confirm = client.get("/feedback/reset-confirm")
    assert confirm.status_code == 200
    assert "Сбросить все оценки?" in confirm.text
    assert "всего 1" in confirm.text
    assert 'action="/feedback/reset"' in confirm.text
    assert 'href="/feedback"' in confirm.text  # отмена
    with session_scope(factory(client)) as session:
        assert len(session.scalars(select(RecipeFeedbackRow)).all()) == 1

    # Существующий POST /feedback/reset по-прежнему работает после подтверждения.
    reset = _post(client, "/feedback/reset", {})
    assert reset.status_code == 303
    assert reset.headers["location"] == "/feedback?reset=1"
    with session_scope(factory(client)) as session:
        assert session.scalars(select(RecipeFeedbackRow)).all() == []


def test_recipe_page_report_form_and_submission(client: TestClient) -> None:
    recipe_id = _seed_recipe(client)
    page = client.get(f"/recipes/{recipe_id}")
    assert page.status_code == 200
    # Честная оговорка P0-05 сохранена, форма P2-12 стоит рядом.
    assert "Состав проверен не полностью" in page.text
    assert "Проверяйте упаковку" in page.text
    assert "Сообщить об ошибке в составе" in page.text
    assert f'action="/recipes/{recipe_id}/report"' in page.text
    assert 'id="report-composition"' in page.text
    assert 'name="text"' in page.text

    # Пустой текст отклоняется понятной ошибкой, запись не создаётся.
    empty = _post(client, f"/recipes/{recipe_id}/report", {"text": "   "})
    assert empty.status_code == 400
    assert "Опишите, что не так в составе рецепта" in empty.text
    with session_scope(factory(client)) as session:
        assert session.scalars(select(RecipeReportRow)).all() == []

    # Без CSRF — 403.
    csrf = client.post(
        f"/recipes/{recipe_id}/report",
        content=urlencode({"text": "В составе есть молоко"}),
        headers={"Content-Type": "application/x-www-form-urlencoded"},
        follow_redirects=False,
    )
    assert csrf.status_code == 403

    saved = _post(client, f"/recipes/{recipe_id}/report", {
        "text": "В составе есть молоко, а в карточке аллергены не указаны",
    })
    assert saved.status_code == 303
    assert saved.headers["location"] == f"/recipes/{recipe_id}?reported=1#report-composition"
    with session_scope(factory(client)) as session:
        rows = session.scalars(select(RecipeReportRow)).all()
        assert [(row.recipe_id, row.status) for row in rows] == [(recipe_id, "new")]
        assert "молоко" in rows[0].document_json

    thanks = client.get(saved.headers["location"])
    assert thanks.status_code == 200
    assert "Спасибо!" in thanks.text
    # Снимок рецепта не изменился: карточка по-прежнему со старым составом.
    assert "Состав проверен не полностью" in thanks.text

    missing = _post(client, "/recipes/999/report", {"text": "Сообщение"})
    assert missing.status_code == 404


def test_reports_visible_only_in_admin_mode(client: TestClient) -> None:
    recipe_id = _seed_recipe(client, "Блюдо с соусом")
    assert _post(client, f"/recipes/{recipe_id}/report", {
        "text": "В составе есть арахис, которого нет в карточке",
    }).status_code == 303

    # Обычному пользователю список жалоб не показывается.
    user_page = client.get("/feedback/reports")
    assert user_page.status_code == 200
    assert "только в режиме администратора" in user_page.text
    assert "арахис" not in user_page.text
    assert "Жалобы на состав" not in client.get("/feedback").text

    # В админ-режиме жалоба видна со ссылкой на карточку и пометкой в /feedback.
    client.cookies.set("mp_mode", "admin")
    try:
        admin_page = client.get("/feedback/reports")
        assert admin_page.status_code == 200
        assert "Блюдо с соусом" in admin_page.text
        assert "В составе есть арахис, которого нет в карточке" in admin_page.text
        assert f'href="/recipes/{recipe_id}"' in admin_page.text
        assert "статус: новая" in admin_page.text
        feedback = client.get("/feedback")
        assert "Жалобы на состав (1)" in feedback.text
    finally:
        client.cookies.delete("mp_mode")

    # Жалоба не зависит от оценок сессии: сброс оценок её не удаляет.
    assert _post(client, "/feedback/reset", {}).status_code == 303
    with session_scope(factory(client)) as session:
        assert len(session.scalars(select(RecipeReportRow)).all()) == 1
