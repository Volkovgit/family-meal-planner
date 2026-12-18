"""P2-07: поиск/фильтры `/recipes`, «избранное» и единые подписи оценок.

Проверяется:
- `CatalogService.list_recipes(criteria=RecipeFilter(...))`: поиск по названию/описанию,
  приём пищи, ограничение по времени, тег/диета, сортировка, «мне нравится»;
- `GET /recipes?q=…&meal=…`: фильтр уменьшает выдачу, счётчик «Найдено N из M»,
  ссылка «Сбросить», кривые значения query не дают 422;
- пагинация: по умолчанию показываем 20 карточек и ссылку «Показать ещё»;
- единые подписи «Нравится / Не нравится» и пояснение в `/recipes` и `/feedback`;
- «избранное» = лайк (`verdict='like'`) без новой таблицы: фильтр `liked=1`.

Офлайн: временная SQLite из фикстур `conftest.py` и `TestClient`.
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
from sqlalchemy.orm import Session, sessionmaker

from app import main
from app.config import DEFAULTS, Settings
from app.db.session import session_scope
from app.services.contracts import (
    Recipe,
    RecipeIngredient,
    RecipeMetadata,
    RecipeNutrition,
    SourceRef,
)
from app.services.recipes.service import CatalogService, RecipeFilter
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


def _seed(
    client: TestClient, title: str, *, meal: str = "obed", kcal: str = "400",
    minutes: int | None = 30, description: str = "", tags: list[str] | None = None,
    diet_tags: list[str] | None = None,
) -> int:
    with session_scope(factory(client)) as session:
        catalog = CatalogService(session)
        ingredient = catalog.add_ingredient(make_ingredient(id=0, name=f"Продукт: {title}"))
        recipe = catalog.add_recipe(Recipe(
            id=0, revision=1, status="approved", title_ru=title, description=description,
            source=SourceRef(name="manual", source_id=f"p2-07-{title}"),
            ingredients=[RecipeIngredient(
                ingredient_id=ingredient.id, quantity=Decimal(200), unit="g",
            )],
            steps=["Смешайте и подавайте."],
            base_servings=Decimal("2"),
            nutrition=RecipeNutrition(
                per_100g={"kcal": Decimal(100)},
                per_portion={"kcal": Decimal(kcal)},
                precision="manual",
            ),
            metadata=RecipeMetadata(
                primary_meal=meal, meal_types=[meal], total_min=minutes,
                tags=tags or [], diet_tags=diet_tags or [],
            ),
        ))
        return recipe.id


def _seed_small_catalog(client: TestClient) -> dict[str, int]:
    return {
        "pasta": _seed(
            client, "Макароны с сыром", meal="obed", kcal="600", minutes=25,
            description="Сытное блюдо из макарон", tags=["быстрое"], diet_tags=["vegetarian"],
        ),
        "porridge": _seed(
            client, "Овсяная каша", meal="zavtrak", kcal="300", minutes=10,
            description="Тёплый завтрак", tags=["варка"],
        ),
        "soup": _seed(
            client, "Борщ", meal="obed", kcal="350", minutes=90,
            description="Борщ с говядиной", tags=["суп"],
        ),
        "salad": _seed(
            client, "Овощной салат", meal="uzhin", kcal="200", minutes=None,
            description="Лёгкий ужин", tags=["салат"], diet_tags=["vegan"],
        ),
    }


# ------------------------------------------------------------ сервис: фильтр


def _stored_recipe(
    catalog: CatalogService, index: int, title: str, *, description: str = "",
    meal: str = "obed", kcal: str = "400", minutes: int | None = 30,
    tags: list[str] | None = None, diet_tags: list[str] | None = None,
) -> Recipe:
    """Рецепт, проходящий все проверки утверждения (ингредиент id=1 уже добавлен)."""
    added = catalog.add_recipe(Recipe(
        id=0, status="approved", title_ru=title, description=description,
        source=SourceRef(name="manual", source_id=f"svc-{index}"),
        ingredients=[RecipeIngredient(ingredient_id=1, quantity=Decimal(10), unit="g")],
        steps=["Смешайте и подавайте."],
        base_servings=Decimal("2"),
        nutrition=RecipeNutrition(
            per_100g={"kcal": Decimal(100)}, per_portion={"kcal": Decimal(kcal)},
            precision="manual",
        ),
        metadata=RecipeMetadata(
            primary_meal=meal, meal_types=[meal], total_min=minutes,
            tags=tags or [], diet_tags=diet_tags or [],
        ),
    ))
    return catalog.approve_recipe(added.id)


def test_catalog_filter_by_query_meal_time_tag_diet(session: Session) -> None:
    catalog = CatalogService(session)
    catalog.add_ingredient(make_ingredient())
    for index, (title, description, meal, minutes, tags, diet) in enumerate([
        ("Макароны с сыром", "Сытное блюдо из макарон", "obed", 25, ["быстрое"], ["vegetarian"]),
        ("Овсяная каша", "Тёплый завтрак", "zavtrak", 10, ["варка"], []),
        ("Овощной салат", "Лёгкий ужин", "uzhin", None, ["салат"], ["vegan"]),
    ], start=1):
        _stored_recipe(
            catalog, index, title, description=description, meal=meal,
            minutes=minutes, tags=tags, diet_tags=diet,
        )
    by_query = catalog.list_recipes(status="approved", criteria=RecipeFilter(q="МАКАРОН"))
    assert [r.title_ru for r in by_query] == ["Макароны с сыром"]
    # Поиск идёт и по описанию, а не только по названию.
    by_description = catalog.list_recipes(status="approved", criteria=RecipeFilter(q="завтрак"))
    assert [r.title_ru for r in by_description] == ["Овсяная каша"]
    assert [r.title_ru for r in catalog.list_recipes(
        status="approved", criteria=RecipeFilter(meal="zavtrak"),
    )] == ["Овсяная каша"]
    # Рецепт без времени не гарантированно укладывается в лимит `max_min`.
    within_time = catalog.list_recipes(status="approved", criteria=RecipeFilter(max_min=30))
    assert {r.title_ru for r in within_time} == {"Макароны с сыром", "Овсяная каша"}
    assert [r.title_ru for r in catalog.list_recipes(
        status="approved", criteria=RecipeFilter(tag="быстрое"),
    )] == ["Макароны с сыром"]
    assert [r.title_ru for r in catalog.list_recipes(
        status="approved", criteria=RecipeFilter(diet="vegetarian"),
    )] == ["Макароны с сыром"]
    liked = catalog.list_recipes(status="approved", criteria=RecipeFilter(liked_ids=frozenset({2})))
    assert [r.title_ru for r in liked] == ["Овсяная каша"]


def test_catalog_filter_sort_orders_and_keeps_unknown_values_last(session: Session) -> None:
    catalog = CatalogService(session)
    catalog.add_ingredient(make_ingredient())
    rows = [
        ("Яблочный салат", "400", 15),
        ("Банан с гранолой", "300", None),
        ("Абрикосовый пудинг", "500", 40),
    ]
    for index, (title, kcal, minutes) in enumerate(rows, start=1):
        _stored_recipe(catalog, index, title, kcal=kcal, minutes=minutes)
    by_kcal = catalog.list_recipes(status="approved", criteria=RecipeFilter(sort="kcal"))
    assert [r.title_ru for r in by_kcal] == [
        "Банан с гранолой", "Яблочный салат", "Абрикосовый пудинг",
    ]
    by_time = catalog.list_recipes(status="approved", criteria=RecipeFilter(sort="time"))
    assert [r.title_ru for r in by_time] == [
        "Яблочный салат", "Абрикосовый пудинг", "Банан с гранолой",
    ]
    by_title = catalog.list_recipes(status="approved", criteria=RecipeFilter(sort="title"))
    assert [r.title_ru for r in by_title] == [
        "Абрикосовый пудинг", "Банан с гранолой", "Яблочный салат",
    ]
    default = catalog.list_recipes(status="approved")
    assert [r.title_ru for r in default] == ["Яблочный салат", "Банан с гранолой", "Абрикосовый пудинг"]


# --------------------------------------------------------------- веб: фильтры


def test_recipes_page_query_and_meal_narrow_results_and_counter(client: TestClient) -> None:
    ids = _seed_small_catalog(client)
    page = client.get("/recipes")
    assert page.status_code == 200
    assert "Всего рецептов: 4" in page.text
    assert 'method="get" action="/recipes"' in page.text
    assert 'for="recipes-q"' in page.text and 'id="recipes-q"' in page.text

    by_query = client.get("/recipes", params={"q": "макароны"})
    assert by_query.status_code == 200
    assert "Найдено 1 из 4" in by_query.text
    assert f'id="recipe-{ids["pasta"]}"' in by_query.text
    assert f'id="recipe-{ids["soup"]}"' not in by_query.text
    # Значение поиска сохраняется в форме, ссылка «Сбросить» появляется.
    assert 'value="макароны"' in by_query.text
    assert 'href="/recipes">Сбросить' in by_query.text

    by_meal = client.get("/recipes?meal=zavtrak")
    assert "Найдено 1 из 4" in by_meal.text
    assert f'id="recipe-{ids["porridge"]}"' in by_meal.text
    assert f'id="recipe-{ids["pasta"]}"' not in by_meal.text
    # Русское название приёма тоже принимается: обед — макароны и борщ.
    lunch = client.get("/recipes?meal=обед")
    assert "Найдено 2 из 4" in lunch.text
    assert f'id="recipe-{ids["pasta"]}"' in lunch.text and f'id="recipe-{ids["soup"]}"' in lunch.text

    by_time = client.get("/recipes?max_min=30")
    assert "Найдено 2 из 4" in by_time.text
    assert f'id="recipe-{ids["pasta"]}"' in by_time.text
    assert f'id="recipe-{ids["porridge"]}"' in by_time.text
    assert f'id="recipe-{ids["salad"]}"' not in by_time.text  # время не указано

    by_tag = client.get("/recipes?tag=суп")
    assert "Найдено 1 из 4" in by_tag.text and f'id="recipe-{ids["soup"]}"' in by_tag.text
    by_diet = client.get("/recipes?diet=vegan")
    assert "Найдено 1 из 4" in by_diet.text and f'id="recipe-{ids["salad"]}"' in by_diet.text


def test_recipes_page_invalid_query_values_do_not_fail(client: TestClient) -> None:
    _seed_small_catalog(client)
    # Кривые значения не дают 422 и не ломают страницу: фильтр просто не применяется.
    for params in ({"meal": "abc"}, {"max_min": "много"}, {"sort": "что-то"},
                   {"limit": "abc"}, {"offset": "-5"}):
        response = client.get("/recipes", params=params)
        assert response.status_code == 200, params
        assert "Всего рецептов: 4" in response.text


def test_recipes_page_pagination_shows_20_and_more_link(client: TestClient) -> None:
    for index in range(25):
        _seed(client, f"Рецепт {index:02d}", meal="obed", kcal="300", minutes=20)
    first = client.get("/recipes")
    assert first.status_code == 200
    assert "Всего рецептов: 25" in first.text
    assert "показано 20" in first.text
    assert first.text.count('class="card recipe-card"') == 20
    assert "Показать ещё" in first.text
    assert 'href="/recipes?offset=20' in first.text

    second = client.get("/recipes?offset=20")
    assert second.status_code == 200
    assert second.text.count('class="card recipe-card"') == 5
    assert "Показать ещё" not in second.text
    assert "Всего рецептов: 25" in second.text
    # Ссылка «Показать ещё» сохраняет фильтры.
    filtered = client.get("/recipes?meal=obed&sort=title")
    assert 'sort=title' in filtered.text and "offset=20" in filtered.text


# ------------------------------------------------------ избранное и подписи


def test_recipes_page_liked_filter_shows_only_liked(client: TestClient) -> None:
    ids = _seed_small_catalog(client)
    assert _post(client, "/feedback/vote", {
        "recipe_id": str(ids["pasta"]), "verdict": "like", "source": "recipes",
    }).status_code == 303
    assert _post(client, "/feedback/vote", {
        "recipe_id": str(ids["soup"]), "verdict": "dislike", "source": "recipes",
    }).status_code == 303

    liked = client.get("/recipes?liked=1")
    assert liked.status_code == 200
    assert "Найдено 1 из 4" in liked.text
    assert f'id="recipe-{ids["pasta"]}"' in liked.text
    assert f'id="recipe-{ids["soup"]}"' not in liked.text
    assert f'id="recipe-{ids["porridge"]}"' not in liked.text
    # Фильтр «Мне нравится» — это лайки из `recipe_feedback` (без новой таблицы).
    assert 'name="liked" value="1" checked' in liked.text
    assert "избранное: 1" in client.get("/recipes").text


def test_recipes_and_feedback_use_unified_vote_labels(client: TestClient) -> None:
    ids = _seed_small_catalog(client)
    recipes = client.get("/recipes").text
    assert '<span aria-hidden="true">❤️</span> Нравится' in recipes
    assert '<span aria-hidden="true">👎</span> Не нравится' in recipes
    assert "Лайк<" not in recipes and "Дизлайк<" not in recipes
    # Пояснение к оценкам: «Нравится» — чаще в меню, «Не нравится» — убирает из меню.
    assert "чаще" in recipes and "меню" in recipes and "убирает блюдо из меню" in recipes
    assert 'aria-label="Нравится: Макароны с сыром"' in recipes
    assert 'aria-label="Не нравится: Макароны с сыром"' in recipes
    assert f'id="recipe-{ids["pasta"]}"' in recipes

    feedback = client.get("/feedback").text
    assert "Нравится — чаще в меню" in feedback and "не попадёт в меню" in feedback
    assert "приоритет" not in feedback.casefold()
    assert "❤️ Нравится" in feedback and "👎 Не нравится" in feedback
