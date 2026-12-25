"""Регрессия простого потока: ссылки меню на анкету и кандидатов (2026-12-07).

Меню из `/start` (`generate_quick_menu`) сохраняет анкету недели без строки
профиля семьи. Страницы `/survey`, `/candidates` и `/preview` не должны падать
с 400 «профиль семьи не задан»: для такой анкеты показывает сохранённую семью,
а «Новый расчёт» ведёт обратно в простой поток `/start`.
"""
from __future__ import annotations

import re
from collections.abc import Iterator
from decimal import Decimal
from pathlib import Path
from typing import Any, cast
from urllib.parse import parse_qs, urlencode, urlsplit

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from sqlalchemy.orm import Session, sessionmaker

from app import main
from app.config import DEFAULTS, Settings
from app.db.session import session_scope
from app.services.contracts import (
    Recipe,
    RecipeIngredient,
    Tool,
)
from app.services.planner.service import PlannerService
from app.services.recipes.service import CatalogService
from app.web.routes import pages
from tests.factories import make_ingredient, make_recipe

Fields = dict[str, str | list[str]]
_MEAL_KCAL = {"zavtrak": "300", "obed": "700", "uzhin": "800"}
_RECIPES_PER_MEAL = 8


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
        assert http.get("/start").status_code == 200
        yield http


def factory(client: TestClient) -> sessionmaker[Session]:
    return cast(sessionmaker[Session], cast(FastAPI, client.app).state.session_factory)


def post(client: TestClient, path: str, data: Fields) -> Any:
    values: Fields = {"csrf_token": client.cookies.get("mp_csrf", ""), **data}
    return client.post(path, content=urlencode(values, doseq=True),
                       headers={"Content-Type": "application/x-www-form-urlencoded"},
                       follow_redirects=False)


def seed_catalog(client: TestClient) -> None:
    with session_scope(factory(client)) as session:
        catalog = CatalogService(session)
        for tool_id in ("stove", "pot", "oven"):
            catalog.add_tool(Tool(id=tool_id, name=tool_id, kind="appliance"))
        recipe_id = 1
        for meal, kcal in _MEAL_KCAL.items():
            for _ in range(_RECIPES_PER_MEAL):
                ingredient = make_ingredient(
                    id=recipe_id, name=f"Продукт {recipe_id}", composition_reviewed=True,
                )
                catalog.add_ingredient(ingredient)
                catalog.add_recipe(_recipe(recipe_id, meal, kcal, ingredient.id))
                recipe_id += 1


def _recipe(recipe_id: int, meal: str, kcal: str, ingredient_id: int) -> Recipe:
    return make_recipe(
        id=recipe_id,
        title=f"{meal}-{recipe_id}",
        meal=meal,
        kcal_per_portion=kcal,
        ingredients=[RecipeIngredient(
            ingredient_id=ingredient_id, quantity=Decimal("200"), unit="g",
        )],
        tools=("stove", "pot"),
    )


def _two_members() -> Fields:
    return {
        "member_id": ["", ""],
        "member_label": ["Даша", "Саша"],
        "member_kcal": ["2000", "2600"],
    }


def menu_id(response: Any) -> int:
    assert response.status_code == 303, response.text
    assert response.headers["location"].startswith("/menu?id=")
    return int(parse_qs(urlsplit(response.headers["location"]).query)["id"][0])


def week_key(client: TestClient, plan_id: int) -> str:
    with session_scope(factory(client)) as session:
        document = PlannerService(session).get_document(plan_id)
    return document.request_snapshot.week_key


def hrefs(html: str) -> list[str]:
    return re.findall(r'href="([^"]+)"', html)


def test_quick_menu_links_open_survey_candidates_and_preview(client: TestClient) -> None:
    seed_catalog(client)
    plan_id = menu_id(post(client, "/start", {**_two_members(), "duration_days": "7"}))
    week = week_key(client, plan_id)

    # /plan на принятом меню простого потока: 200, «Новый расчёт» ведёт в /start,
    # ссылка на кандидатов присутствует и открывается. Ссылки на анкету из удалённой
    # админ-навигации в плане больше нет, но сам /survey?week=… остаётся доступен.
    plan = client.get(f"/plan?id={plan_id}")
    assert plan.status_code == 200, plan.text
    links = hrefs(plan.text)
    assert "/start" in links, plan.text
    assert f"/survey?week={week}" not in links
    assert any(link.startswith(f"/candidates?week={week}") for link in links)

    survey = client.get(f"/survey?week={week}")
    assert survey.status_code == 200, survey.text
    # Семья из анкеты простого потока показана на шаге периода (без профиля настроек).
    period_step = client.get(f"/survey?week={week}&step=3")
    assert period_step.status_code == 200, period_step.text
    assert "Даша" in period_step.text and "Саша" in period_step.text

    candidates = client.get(f"/candidates?week={week}")
    assert candidates.status_code == 200, candidates.text


def test_quick_menu_draft_preview_and_result_links(client: TestClient) -> None:
    seed_catalog(client)
    plan_id = menu_id(post(client, "/start", {**_two_members(), "duration_days": "7"}))
    week = week_key(client, plan_id)
    with session_scope(factory(client)) as session:
        service = PlannerService(session)
        draft_id = service.save_draft(service.get_document(plan_id))

    preview = client.get(f"/preview?id={draft_id}")
    assert preview.status_code == 200, preview.text
    preview_links = hrefs(preview.text)
    assert any(link.startswith(f"/candidates?week={week}") for link in preview_links)
