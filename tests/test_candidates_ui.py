"""`/candidates` и форма замены: диета, нехватка рецептов, понятные тексты (P1-05)."""
from __future__ import annotations

from collections.abc import Iterator
from decimal import Decimal
from pathlib import Path
from typing import cast

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from sqlalchemy.orm import Session, sessionmaker

from app import main
from app.config import DEFAULTS, Settings
from app.db.session import session_scope
from app.services.contracts import (
    FamilyProfile,
    Recipe,
    RecipeIngredient,
    RecipeMetadata,
    Tool,
)
from app.services.planner.service import PlannerService
from app.services.profile.service import ProfileService
from app.services.recipes.service import CatalogService
from app.web.routes import pages
from tests.factories import make_ingredient, make_recipe, make_request

_MEAL_KCAL = {"zavtrak": "300", "obed": "700", "uzhin": "800"}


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
        assert http.get("/start").status_code == 200
        yield http


def factory(client: TestClient) -> sessionmaker[Session]:
    return cast(sessionmaker[Session], cast(FastAPI, client.app).state.session_factory)


def _recipe(recipe_id: int, meal: str, kcal: str, ingredient_id: int,
            *, diet_tags: list[str] | None = None) -> Recipe:
    metadata = RecipeMetadata(
        primary_meal=meal, meal_types=[meal], total_min=30, active_min=15,
        diet_tags=diet_tags or [],
    )
    return make_recipe(
        id=recipe_id, title=f"{meal}-{recipe_id}", meal=meal, kcal_per_portion=kcal,
        ingredients=[RecipeIngredient(ingredient_id=ingredient_id, quantity=Decimal("200"), unit="g")],
        tools=("stove", "pot"), metadata=metadata,
    )


def _seed(
    client: TestClient, *, per_meal: dict[str, int],
    diet_tags: dict[str, list[str]] | None = None,
) -> None:
    with session_scope(factory(client)) as session:
        catalog = CatalogService(session)
        for tool_id in ("stove", "pot"):
            catalog.add_tool(Tool(id=tool_id, name=tool_id, kind="appliance"))
        recipe_id = 1
        for meal, count in per_meal.items():
            for _ in range(count):
                ingredient = make_ingredient(
                    id=recipe_id, name=f"Продукт {recipe_id}", composition_reviewed=True,
                )
                catalog.add_ingredient(ingredient)
                catalog.add_recipe(_recipe(
                    recipe_id, meal, _MEAL_KCAL[meal], ingredient.id,
                    diet_tags=(diet_tags or {}).get(meal),
                ))
                recipe_id += 1


def _save_week_request(client: TestClient, **updates: object) -> str:
    request = make_request(**updates)
    with session_scope(factory(client)) as session:
        service = ProfileService(session)
        service.save_profile(FamilyProfile.model_validate({
            "members": [member.model_dump() for member in request.members],
            "available_tool_ids": request.available_tool_ids,
            "restrictions_answered": True,
            "tools_answered": True,
            **{
                key: value for key, value in updates.items()
                if key in {"no_repeat_days", "diet", "allergen_exclusions",
                           "excluded_ingredient_ids"}
            },
        }))
        service.save_week_request(request)
    return request.week_key


def test_candidates_shows_diet_by_day_notice(client: TestClient) -> None:
    _seed(client, per_meal={"zavtrak": 1, "obed": 1, "uzhin": 1})
    week = _save_week_request(client, diet="вегетарианская по пятницам")
    response = client.get(f"/candidates?week={week}")
    assert response.status_code == 200
    body = response.text
    assert "Диета по дням не поддерживается" in body
    assert 'id="diet-notice"' in body
    assert 'role="alert"' in body


def test_candidates_shows_shortage_and_recommendations(client: TestClient) -> None:
    """Нехватка рецептов: сколько доступно/нужно и что сделать (P1-05)."""
    _seed(client, per_meal={"zavtrak": 2, "obed": 4, "uzhin": 4})
    week = _save_week_request(client, no_repeat_days=4)
    response = client.get(f"/candidates?week={week}")
    assert response.status_code == 200
    body = response.text
    assert 'id="capacity-shortage"' in body
    assert "Не хватает разных рецептов" in body
    assert "Завтрак" in body
    assert "доступно 2" in body
    assert "нужно 4" in body
    assert "Уменьшить окно повторов с 4 до 2 дн." in body
    assert 'href="/setup#repeat-preferences"' in body
    assert 'href="/setup#kitchen-tools"' in body


def test_candidates_no_shortage_section_when_enough_recipes(client: TestClient) -> None:
    _seed(client, per_meal={"zavtrak": 4, "obed": 4, "uzhin": 4})
    week = _save_week_request(client, no_repeat_days=4)
    response = client.get(f"/candidates?week={week}")
    assert response.status_code == 200
    assert 'id="capacity-shortage"' not in response.text


def test_replace_form_wording_has_no_jargon(client: TestClient) -> None:
    """P1-05: в форме замены нет «Проверенная карточка» и «отдельный черновик»."""
    _seed(client, per_meal={"zavtrak": 2, "obed": 2, "uzhin": 2})
    week = _save_week_request(client, no_repeat_days=2)
    with session_scope(factory(client)) as session:
        service = PlannerService(session)
        result = service.generate_for_week(week)
        assert result.status == "ready", result.reasons
        plan_id = service.save_plan(result)
    response = client.get(f"/plan?id={plan_id}")
    assert response.status_code == 200
    body = response.text
    assert "Проверенная карточка" not in body
    assert "отдельном черновике" not in body
    assert "Выберите блюдо на замену" in body
    assert "Проверить замену" in body


def test_menu_page_has_no_diet_issue_with_normalized_diet(client: TestClient) -> None:
    """«вегетарианская» из профиля больше не блокирует меню как неподходящая диета."""
    _seed(
        client,
        per_meal={"zavtrak": 4, "obed": 4, "uzhin": 4},
        diet_tags={"zavtrak": ["vegetarian"], "obed": ["vegetarian"], "uzhin": ["vegetarian"]},
    )
    week = _save_week_request(client, diet="вегетарианская", no_repeat_days=2)
    response = client.get(f"/candidates?week={week}")
    assert response.status_code == 200
    assert "Не подходит под диету" not in response.text
    assert "Доступные рецепты" in response.text


def test_candidates_unknown_diet_warns(client: TestClient) -> None:
    _seed(client, per_meal={"zavtrak": 1, "obed": 1, "uzhin": 1})
    week = _save_week_request(client, diet="кетогенная")
    response = client.get(f"/candidates?week={week}")
    assert response.status_code == 200
    assert "не распознана" in response.text
    assert "вегетарианскую, веганскую, без глютена и без молочного" in response.text
