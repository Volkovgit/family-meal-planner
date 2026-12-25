"""Тексты и термины UI (P2-09) и позиционирование/пустые состояния (P2-13).

Проверяется без живой сети и на временной SQLite:
- на `/start` есть позиционирование «офлайн, без аккаунтов и подписок» и шаги;
- в шапке нет «Вкусы», на `/feedback` — «Оценки блюд» и пояснение без «приоритета»;
- в форме замены и подсказках нет жаргона «Проверенная карточка»/«отдельном черновике»;
- подписи приёмов пищи (`.meal-label`) крупнее и контрастнее (WCAG AA);
- в отчёте/PDF проценты с запятой и знаком «−»: «−1,2%», а не «-1.2%»;
- технические поля («Версия меню», «₽», «Бюджет») не попадают в компактный PDF.
"""
from __future__ import annotations

import re
from collections.abc import Iterator
from decimal import Decimal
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
from app.services.contracts import Recipe, RecipeIngredient, SourceRef, Tool
from app.services.recipes.service import CatalogService
from app.services.report.compact import render_compact_html
from app.services.report.renderer import _percent, render_text
from app.web.routes import pages
from tests.factories import make_ingredient, make_plan, make_recipe

Fields = dict[str, str | list[str]]
_MEAL_KCAL = {"zavtrak": "300", "obed": "700", "uzhin": "800"}
_STYLES = Path(pages.__file__).resolve().parent.parent / "static" / "styles.css"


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


def _seed(client: TestClient, per_meal: int = 2) -> None:
    with session_scope(factory(client)) as session:
        catalog = CatalogService(session)
        for tool_id in ("stove", "pot", "oven"):
            catalog.add_tool(Tool(id=tool_id, name=tool_id, kind="appliance"))
        recipe_id = 1
        for meal, kcal in _MEAL_KCAL.items():
            for _ in range(per_meal):
                ingredient = make_ingredient(
                    id=recipe_id, name=f"Продукт {recipe_id}", composition_reviewed=True,
                )
                catalog.add_ingredient(ingredient)
                catalog.add_recipe(_recipe(recipe_id, meal, kcal, ingredient.id))
                recipe_id += 1


def _two_members() -> Fields:
    return {
        "member_id": ["", ""],
        "member_label": ["Галина", "Александр"],
        "member_kcal": ["1800", "2400"],
    }


def _plan_id(client: TestClient) -> int:
    _seed(client)
    response = post(client, "/start", {**_two_members(), "duration_days": "7"})
    assert response.status_code == 303, response.text
    assert response.headers["location"].startswith("/menu?id=")
    return int(response.headers["location"].split("id=")[1].split("&")[0])


# ------------------------------------------------------------------ P2-13 /start


def test_start_has_offline_positioning_and_steps(client: TestClient) -> None:
    """P2-13: на /start есть 2–3 строки о локальности и краткие шаги."""
    body = client.get("/start").text
    assert "Работает офлайн на вашем компьютере. Без аккаунтов и подписок. Данные остаются у семьи." in body
    assert "Укажите, кто ест." in body
    assert "Получите меню на 7 или 31 день." in body
    assert "Откройте список покупок и скачайте PDF для печати." in body
    assert 'id="about-app"' in body
    assert "<h1>Составим меню для семьи</h1>" in body


def test_start_has_no_jargon_profile_wording(client: TestClient) -> None:
    body = client.get("/start").text
    assert "не защита доступа" not in body
    assert "Вкусы" not in body


# ------------------------------------------------------------------ P2-09 навигация и /feedback


def test_base_nav_uses_ocenki_blyud_not_vkusi(client: TestClient) -> None:
    body = client.get("/start").text
    assert 'href="/feedback">❤️ Оценки блюд' in body
    assert "Вкусы" not in body
    assert "не защита доступа" not in body


def test_feedback_page_wording_has_no_prioritet_and_explains_like_dislike(client: TestClient) -> None:
    _seed(client)
    body = client.get("/feedback").text
    assert "<h1>Оценки блюд</h1>" in body
    assert "Нравится — чаще в меню; Не нравится — не попадёт в меню" in body
    assert "Оценки хранятся только на этом компьютере." in body
    assert "приоритет" not in body.casefold()
    assert "Вкусы" not in body


def test_replace_form_has_no_jargon_terms(client: TestClient) -> None:
    plan_id = _plan_id(client)
    body = client.get(f"/plan?id={plan_id}").text
    assert "Проверенная карточка" not in body
    assert "отдельном черновике" not in body
    assert "Проверить замену" in body
    assert "Изменить число порций" in body


# ------------------------------------------------------------------ P2-09 стили (крупнее/контрастнее)


def test_meal_label_is_bigger_and_uses_high_contrast_text() -> None:
    css = _STYLES.read_text(encoding="utf-8")
    match = re.search(r"\.meal-label\s*\{([^}]*)\}", css)
    assert match is not None
    rule = match.group(1)
    size = float(re.search(r"font-size:\s*(\d*\.?\d+)rem", rule).group(1))
    assert size >= 0.95
    assert "var(--text)" in rule or "var(--accent-dark)" in rule
    assert "--text: #34291f" in css  # контраст на #fffdf9 ≈ 13.9:1 (AA)
    # .small/.muted — не мельче 0.9rem на ключевых страницах.
    small = re.search(r"\.small,\s*\.muted\s*\{([^}]*)\}", css)
    assert small is not None
    assert float(re.search(r"font-size:\s*(\d*\.?\d+)rem", small.group(1)).group(1)) >= 0.9


# ------------------------------------------------------------------ P2-13 пустые состояния


def test_recipes_empty_state_is_humane(client: TestClient) -> None:
    """Пустой `/recipes` — человеческий текст без «утверждённых» (P2-13)."""
    source = (Path(pages.__file__).resolve().parent.parent / "templates" / "recipes.html").read_text(
        encoding="utf-8",
    )
    assert "Пока рецептов нет" in source
    assert "Пока нет утверждённых рецептов" not in source
    body = client.get("/recipes").text
    assert "Пока рецептов нет" in body


def test_my_recipes_non_empty_has_import_and_catalog_links(client: TestClient) -> None:
    """P10: у непустого списка «Мои рецепты» есть ссылки на импорт по ссылке и каталог."""
    with session_scope(factory(client)) as session:
        CatalogService(session).add_recipe(Recipe(
            id=0, revision=1, status="needs_review", title_ru="Моя карточка",
            source=SourceRef(name="manual", source_id="my-1"),
        ))
    body = client.get("/my-recipes").text
    assert "Моя карточка" in body
    nav = body.split('aria-label="Действия с рецептами"', 1)[1].split("</nav>", 1)[0]
    assert 'href="/recipes/import"' in nav
    assert "Импортировать рецепт по ссылке" in nav
    assert 'href="/catalog"' in nav
    assert "Каталог" in nav


# ------------------------------------------------------------------ P2-09 проценты в отчёте/PDF


def test_percent_uses_comma_and_typographic_minus() -> None:
    assert _percent(Decimal("-1.2")) == "−1,2%"
    assert _percent(Decimal("11.1")) == "+11,1%"
    assert _percent(Decimal("-0.04")) == "+0%"
    assert _percent(Decimal("0")) == "+0%"


def test_report_daily_calories_use_comma_percent() -> None:
    plan = make_plan()
    text = render_text(plan)
    assert "ккал (+0%)" in text
    assert "ккал (−25%)" in text  # типографский минус и без «,0»
    assert "+0.0%" not in text and "-25.0%" not in text


def test_compact_pdf_has_no_technical_version_or_rubles() -> None:
    plan = make_plan()
    html = render_compact_html(plan)
    for hidden in ("Версия меню", "Сумма покупки", "₽", "Бюджет", "КБЖУ"):
        assert hidden not in html, hidden
    assert "Меню на холодильник" in html


def test_report_daily_lines_have_no_dot_percent() -> None:
    """В дневной таблице отчёта проценты с запятой и без «-1.2%»."""
    plan = make_plan()
    text = render_text(plan)
    for line in text.splitlines():
        if "ккал (" in line and "%" in line:
            assert "." not in line.split("ккал (", 1)[1].split("%", 1)[0], line
    assert re.search(r"\d+ ккал \([+\u2212]\d+%\)", text)


# ------------------------------------------------------------------ P25/P27/P29: тексты и навигация


def test_recipes_page_has_discovery_links_empty_and_filled(client: TestClient) -> None:
    """P25: на `/recipes` постоянно доступны импорт, «Мои рецепты» и каталог."""
    empty = client.get("/recipes").text
    assert "Пока рецептов нет" in empty
    assert "«Составить меню»" not in empty
    nav = empty.split('aria-label="Действия с рецептами"', 1)[1].split("</nav>", 1)[0]
    assert 'href="/recipes/import"' in nav
    assert 'href="/my-recipes"' in nav
    assert 'href="/catalog"' in nav

    _seed(client, per_meal=1)
    filled = client.get("/recipes").text
    nav_filled = filled.split('aria-label="Действия с рецептами"', 1)[1].split("</nav>", 1)[0]
    assert 'href="/recipes/import"' in nav_filled
    assert 'href="/my-recipes"' in nav_filled


def test_recipes_filter_empty_state_does_not_claim_no_recipes(client: TestClient) -> None:
    _seed(client, per_meal=1)
    body = client.get("/recipes?q=щщщщщ").text
    assert "По выбранным фильтрам ничего не найдено." in body
    assert "Пока нет рецептов." not in body
    assert '<a href="/recipes">Сбросить фильтры</a>' in body


def test_recipes_intro_does_not_promise_steps_on_card(client: TestClient) -> None:
    _seed(client, per_meal=1)
    body = client.get("/recipes").text
    assert "шаги — в карточке рецепта" in body
    assert "состав, ограничения и шаги" not in body
    assert "в фильтре «Мне нравится (избранное)»" in body


def test_feedback_without_recipes_shows_empty_state(client: TestClient) -> None:
    """P25: при 0 рецептов `/feedback` не говорит «Все рецепты оценены» и не предлагает сброс."""
    body = client.get("/feedback").text
    assert "Пока нет рецептов для оценки" in body
    assert "Все рецепты оценены" not in body
    assert "Сбросить все оценки" not in body
    assert 'href="/feedback/reset-confirm"' not in body


def test_feedback_hides_reset_when_no_ratings(client: TestClient) -> None:
    _seed(client, per_meal=1)
    body = client.get("/feedback").text
    assert 'href="/feedback/reset-confirm"' not in body
    assert "Сбросить все оценки" not in body


def test_setup_copy_fixes_and_tools_link(client: TestClient) -> None:
    body = client.get("/setup").text
    assert 'placeholder="Например: вегетарианская"' in body
    assert "Проверенный тег диеты" not in body
    assert "Не повторять одно блюдо (дней)" in body
    assert 'href="/catalog?kind=tool"' in body
    assert "Настроить справочник инструментов" in body
    assert "Отметьте продукты, которые не любите" in body
    assert "Это не запрет и не аллергия. Отметьте продукты, которые нельзя есть" not in body


def test_catalog_status_is_human_readable_and_has_recipe_links(client: TestClient) -> None:
    _seed(client, per_meal=1)
    body = client.get("/catalog?kind=recipe").text
    assert "утверждён, версия 1" in body
    assert "— approved" not in body
    nav = body.split('aria-label="Действия с рецептами"', 1)[1].split("</nav>", 1)[0]
    assert 'href="/recipes/import"' in nav
    assert 'href="/my-recipes"' in nav


def test_index_period_dates_are_human_readable(client: TestClient) -> None:
    """B9: период и даты сохранённых меню — по-русски, ISO остаётся в datetime."""
    body = client.get("/?week=2026-W52").text
    assert "21.12.2026" in body and "27.12.2026" in body
    assert 'datetime="2026-12-21"' in body
    assert "2026-12-21 — 2026-12-27" not in body
