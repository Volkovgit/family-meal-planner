"""Локальные оценки рецептов: сервис, страница, фильтр и приоритет."""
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
from app.db.models import RecipeFeedbackRow
from app.db.session import session_scope
from app.services.contracts import RecipeImage, RecipeIngredient, SourceRef
from app.services.feedback import FeedbackService
from app.services.planner.filtering import filter_recipes
from app.services.planner.search import _static_score
from app.services.recipes.service import CatalogService
from app.web.routes import pages
from tests.factories import make_ingredient, make_recipe, make_request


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
        yield http


def factory(client: TestClient) -> sessionmaker[Session]:
    return cast(sessionmaker[Session], cast(FastAPI, client.app).state.session_factory)


def seed_recipe(client: TestClient, title: str = "Каша с фото") -> int:
    with session_scope(factory(client)) as session:
        catalog = CatalogService(session)
        ingredient = catalog.add_ingredient(make_ingredient(id=0, name=f"Продукт: {title}"))
        recipe = catalog.add_recipe(make_recipe(
            id=0, title=title, tools=None,
            source=SourceRef(name="manual", source_id=f"test-{title}"),
            image=RecipeImage(source_url="https://example.test/photo.jpg", alt=title),
            description="Короткое описание из базы.",
            ingredients=[RecipeIngredient(ingredient_id=ingredient.id,
                                           quantity=Decimal("200"), unit="g")],
        ))
        return recipe.id


def _post(client: TestClient, path: str, data: dict[str, str]):
    values = {"csrf_token": client.cookies.get("mp_csrf", ""), **data}
    return client.post(path, content=urlencode(values),
                       headers={"Content-Type": "application/x-www-form-urlencoded"},
                       follow_redirects=False)


def test_feedback_service_replaces_and_resets(session: Session) -> None:
    catalog = CatalogService(session)
    catalog.add_ingredient(make_ingredient())
    recipe = catalog.add_recipe(make_recipe(tools=None))
    service = FeedbackService(session)
    service.set_verdict("session-a", recipe.id, "like")
    assert service.verdicts("session-a") == {recipe.id: "like"}
    service.set_verdict("session-a", recipe.id, "dislike")
    assert service.verdicts("session-a") == {recipe.id: "dislike"}
    assert service.remove_verdict("session-a", recipe.id) is True
    assert service.remove_verdict("session-a", recipe.id) is False
    service.set_verdict("session-a", recipe.id, "like")
    assert service.reset("session-a") == 1
    assert service.verdicts("session-a") == {}


def test_feedback_page_vote_and_reset(client: TestClient) -> None:
    recipe_id = seed_recipe(client)
    first = client.get("/feedback")
    assert first.status_code == 200
    assert "Каша с фото" in first.text
    assert "Короткое описание" in first.text
    assert 'data-feedback-card' in first.text and 'id="feedback-stage"' in first.text
    assert 'data-feedback-form="like"' in first.text and 'data-feedback-form="dislike"' in first.text
    assert 'href="/feedback/rated"' in first.text and "feedback.js" in first.text
    assert client.cookies.get("mp_session")

    voted = _post(client, "/feedback/vote", {"recipe_id": str(recipe_id), "verdict": "like"})
    assert voted.status_code == 303
    assert voted.headers["location"] == "/feedback"
    with session_scope(factory(client)) as session:
        rows = session.scalars(select(RecipeFeedbackRow)).all()
        assert [(row.recipe_id, row.verdict) for row in rows] == [(recipe_id, "like")]

    again = client.get(f"/feedback?recipe={recipe_id}")
    assert "Ваша оценка: нравится" in again.text

    reset = _post(client, "/feedback/reset", {})
    assert reset.status_code == 303
    with session_scope(factory(client)) as session:
        assert session.scalars(select(RecipeFeedbackRow)).all() == []
    after_reset = client.get("/feedback?reset=1")
    assert "Все оценки сброшены" in after_reset.text
    assert "Каша с фото" in after_reset.text


def test_feedback_rated_list_changes_and_removes_verdicts(client: TestClient) -> None:
    first_id = seed_recipe(client, "Первый рецепт")
    second_id = seed_recipe(client, "Второй рецепт")
    assert client.get("/feedback").status_code == 200
    assert _post(
        client, "/feedback/vote", {"recipe_id": str(first_id), "verdict": "like"},
    ).status_code == 303
    assert _post(
        client, "/feedback/vote", {"recipe_id": str(second_id), "verdict": "dislike"},
    ).status_code == 303

    rated = client.get("/feedback/rated")
    assert rated.status_code == 200
    assert "Первый рецепт" in rated.text and "Второй рецепт" in rated.text
    assert "❤️ Нравится" in rated.text and "👎 Не нравится" in rated.text
    assert "Убрать оценку" in rated.text

    changed = _post(client, "/feedback/vote", {
        "recipe_id": str(first_id), "verdict": "dislike", "source": "rated",
    })
    assert changed.status_code == 303
    assert changed.headers["location"] == "/feedback/rated?updated=1"
    with session_scope(factory(client)) as session:
        rows = session.scalars(select(RecipeFeedbackRow)).all()
        assert {row.recipe_id: row.verdict for row in rows} == {
            first_id: "dislike", second_id: "dislike",
        }

    removed = _post(client, "/feedback/remove", {"recipe_id": str(first_id)})
    assert removed.status_code == 303
    assert removed.headers["location"] == "/feedback/rated?removed=1"
    with session_scope(factory(client)) as session:
        rows = session.scalars(select(RecipeFeedbackRow)).all()
        assert [(row.recipe_id, row.verdict) for row in rows] == [(second_id, "dislike")]
    after = client.get("/feedback/rated?removed=1")
    assert "Оценка убрана" in after.text
    assert "Первый рецепт" not in after.text and "Второй рецепт" in after.text


def test_recipes_page_votes_inline_and_keeps_verdict_state(client: TestClient) -> None:
    recipe_id = seed_recipe(client, "Рецепт для лайка")
    page = client.get("/recipes")
    assert page.status_code == 200
    assert f'id="recipe-{recipe_id}"' in page.text
    assert "data-recipe-vote" in page.text and "recipes.js" in page.text
    assert 'data-verdict="like" aria-pressed="false"' in page.text
    values = {
        "csrf_token": client.cookies.get("mp_csrf", ""),
        "recipe_id": str(recipe_id),
        "verdict": "like",
        "source": "recipes",
    }
    ajax = client.post(
        "/feedback/vote",
        content=urlencode(values),
        headers={
            "Content-Type": "application/x-www-form-urlencoded",
            "X-Requested-With": "fetch",
        },
        follow_redirects=False,
    )
    assert ajax.status_code == 204
    updated = client.get("/recipes")
    assert 'data-verdict="like" aria-pressed="true"' in updated.text
    assert 'data-verdict="dislike" aria-pressed="false"' in updated.text
    fallback = _post(client, "/feedback/vote", {
        "recipe_id": str(recipe_id), "verdict": "dislike", "source": "recipes",
    })
    assert fallback.status_code == 303
    assert fallback.headers["location"] == f"/recipes#recipe-{recipe_id}"


def test_feedback_page_scoped_vote_and_unknown_slot(client: TestClient) -> None:
    recipe_id = seed_recipe(client)
    assert client.get("/feedback").status_code == 200

    voted = _post(client, "/feedback/vote", {
        "recipe_id": str(recipe_id), "verdict": "like", "meal_slot": "perekus",
    })
    assert voted.status_code == 303
    assert voted.headers["location"] == "/feedback?meal=perekus"
    with session_scope(factory(client)) as session:
        rows = session.scalars(select(RecipeFeedbackRow)).all()
        assert [(row.recipe_id, row.meal_slot, row.verdict) for row in rows] == [
            (recipe_id, "perekus", "like"),
        ]

    page = client.get(f"/feedback?meal=perekus&recipe={recipe_id}")
    assert page.status_code == 200
    assert "Ваша оценка для этого приёма: нравится" in page.text
    assert "Завтрак" in page.text
    assert "Перекус" in page.text
    other = client.get(f"/feedback?meal=zavtrak&recipe={recipe_id}")
    assert "Ваша оценка" not in other.text

    assert client.get("/feedback?meal=brunch").status_code == 400
    rejected = _post(client, "/feedback/vote", {
        "recipe_id": str(recipe_id), "verdict": "like", "meal_slot": "brunch",
    })
    assert rejected.status_code == 400
    with session_scope(factory(client)) as session:
        assert len(session.scalars(select(RecipeFeedbackRow)).all()) == 1


def test_disliked_recipe_is_excluded_and_liked_scores_higher() -> None:
    ingredient = make_ingredient()
    liked = make_recipe(id=1, tools=None)
    disliked = make_recipe(id=2, tools=None)
    request = make_request(liked_recipe_ids=[1], disliked_recipe_ids=[2])
    result = filter_recipes([liked, disliked], request, {ingredient.id: ingredient})
    assert [recipe.id for recipe in result.by_meal["zavtrak"]] == [1]
    assert any(reason.reason == "disliked" for reason in result.excluded)
    assert _static_score(liked, set(), set(), {1}) > _static_score(liked, set(), set(), set())
