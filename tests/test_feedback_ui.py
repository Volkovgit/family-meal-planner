"""Регрессии UI оценок: слоты, «Все», «Мои оценки», удаление, сброс."""
from __future__ import annotations

import re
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
from app.services.recipes.service import CatalogService
from app.web.routes import pages
from tests.factories import make_ingredient, make_recipe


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


def _factory(client: TestClient) -> sessionmaker[Session]:
    return cast(sessionmaker[Session], cast(FastAPI, client.app).state.session_factory)


def _seed_recipe(client: TestClient, title: str) -> int:
    with session_scope(_factory(client)) as session:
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


def _rows(client: TestClient) -> list[tuple[int, str, str]]:
    with session_scope(_factory(client)) as session:
        return sorted(
            (row.recipe_id, row.meal_slot, row.verdict)
            for row in session.scalars(select(RecipeFeedbackRow)).all()
        )


def _card(text: str) -> str:
    start = text.find("data-feedback-card")
    assert start != -1
    hint = text.find('<p class="swipe-hint">', start)
    assert hint != -1
    end = text.find("</p>", hint)
    assert end != -1
    return text[start:end + len("</p>")]


def _pressed(fragment: str, css_class: str) -> str:
    match = re.search(rf'class="{css_class}"[^>]*aria-pressed="(true|false)"', fragment)
    assert match is not None
    return match.group(1)


def test_slot_and_any_likes_show_in_all_counters_and_my_ratings(client: TestClient) -> None:
    first = _seed_recipe(client, "Завтрак-любимый")
    second = _seed_recipe(client, "Обед-любимый")
    third = _seed_recipe(client, "Общий-любимый")
    _seed_recipe(client, "Следующий-рецепт")
    assert client.get("/feedback").status_code == 200

    voted = _post(client, "/feedback/vote", {
        "recipe_id": str(first), "verdict": "like", "meal_slot": "zavtrak",
    })
    assert voted.status_code == 303
    assert voted.headers["location"] == "/feedback?meal=zavtrak"
    assert _post(client, "/feedback/vote", {
        "recipe_id": str(second), "verdict": "like", "meal_slot": "obed",
    }).status_code == 303
    assert _post(client, "/feedback/vote", {
        "recipe_id": str(third), "verdict": "like",
    }).status_code == 303

    overall = client.get("/feedback")
    assert "Оценено 3 из 4 · ❤️ 3 · 👎 0" in overall.text
    assert "Мои оценки (3)" in overall.text
    card = _card(overall.text)
    assert "Следующий-рецепт" in card
    assert _pressed(card, "feedback-like") == "false"
    assert _pressed(card, "feedback-dislike") == "false"

    selected = client.get(f"/feedback?recipe={first}")
    selected_card = _card(selected.text)
    assert "Ваша оценка: нравится" in selected_card
    assert _pressed(selected_card, "feedback-like") == "true"
    assert _pressed(selected_card, "feedback-dislike") == "false"

    meal_page = client.get("/feedback?meal=zavtrak")
    assert "Оценено 2 из 4 · ❤️ 2 · 👎 0" in meal_page.text
    assert "Мои оценки (3)" in meal_page.text
    assert 'href="/feedback?meal=zavtrak" aria-current="page"' in meal_page.text
    assert "Обед-любимый" in _card(meal_page.text)

    rated = client.get("/feedback/rated")
    assert rated.status_code == 200
    assert "Оценок: 3 · рецептов: 3 · ❤️ 3 · 👎 0" in rated.text
    for title in ("Завтрак-любимый", "Обед-любимый", "Общий-любимый"):
        assert title in rated.text
    assert "Следующий-рецепт" not in rated.text
    assert "для всех приёмов" in rated.text
    assert "Завтрак" in rated.text and "Обед" in rated.text
    assert 'name="meal_slot" value="zavtrak"' in rated.text
    assert 'name="meal_slot" value="obed"' in rated.text
    assert 'name="meal_slot" value="any"' in rated.text

    changed = _post(client, "/feedback/vote", {
        "recipe_id": str(first), "verdict": "dislike",
        "meal_slot": "zavtrak", "source": "rated",
    })
    assert changed.status_code == 303
    assert changed.headers["location"] == "/feedback/rated?updated=1"
    assert _rows(client) == sorted([
        (first, "zavtrak", "dislike"),
        (second, "obed", "like"),
        (third, "any", "like"),
    ])
    changed_page = client.get("/feedback/rated?updated=1")
    assert "Оценка обновлена." in changed_page.text
    assert "Оценок: 3 · рецептов: 3 · ❤️ 2 · 👎 1" in changed_page.text

    removed = _post(client, "/feedback/remove", {
        "recipe_id": str(first), "meal_slot": "zavtrak",
    })
    assert removed.status_code == 303
    assert removed.headers["location"] == "/feedback/rated?removed=1"
    assert _rows(client) == sorted([(second, "obed", "like"), (third, "any", "like")])
    rated_after = client.get("/feedback/rated?removed=1")
    assert "Оценка убрана" in rated_after.text
    assert "Завтрак-любимый" not in rated_after.text
    assert "Обед-любимый" in rated_after.text and "Общий-любимый" in rated_after.text
    assert "Оценок: 2 · рецептов: 2 · ❤️ 2 · 👎 0" in rated_after.text

    overall_after = client.get("/feedback")
    assert "Оценено 2 из 4 · ❤️ 2 · 👎 0" in overall_after.text
    assert "Мои оценки (2)" in overall_after.text
    assert "Завтрак-любимый" in _card(overall_after.text)


def test_remove_without_scope_removes_all_recipe_ratings_and_reset_counts_all_scopes(
    client: TestClient,
) -> None:
    first = _seed_recipe(client, "Первый рецепт")
    second = _seed_recipe(client, "Второй рецепт")
    _seed_recipe(client, "Третий рецепт")
    assert client.get("/feedback").status_code == 200

    assert _post(client, "/feedback/vote", {
        "recipe_id": str(first), "verdict": "like",
    }).status_code == 303
    assert _post(client, "/feedback/vote", {
        "recipe_id": str(first), "verdict": "dislike", "meal_slot": "obed",
    }).status_code == 303
    assert _post(client, "/feedback/vote", {
        "recipe_id": str(second), "verdict": "like", "meal_slot": "zavtrak",
    }).status_code == 303

    confirm = client.get("/feedback/reset-confirm")
    assert confirm.status_code == 200
    assert "❤️ 2 и 👎 1 (всего 3)" in confirm.text

    rated = client.get("/feedback/rated")
    assert "Оценок: 3 · рецептов: 2 · ❤️ 2 · 👎 1" in rated.text
    assert rated.text.count('class="feedback-row"') == 3

    removed = _post(client, "/feedback/remove", {"recipe_id": str(first)})
    assert removed.status_code == 303
    assert _rows(client) == [(second, "zavtrak", "like")]
    after_remove = client.get("/feedback/rated")
    assert "Первый рецепт" not in after_remove.text
    assert "Оценок: 1 · рецептов: 1 · ❤️ 1 · 👎 0" in after_remove.text

    confirm_after_remove = client.get("/feedback/reset-confirm")
    assert "❤️ 1 и 👎 0 (всего 1)" in confirm_after_remove.text

    assert _post(client, "/feedback/reset", {}).status_code == 303
    assert _rows(client) == []
    reset_page = client.get("/feedback?reset=1")
    assert "Все оценки сброшены" in reset_page.text
    assert "Оценено 0 из 3 · ❤️ 0 · 👎 0" in reset_page.text
    assert "Мои оценки (0)" in reset_page.text
    assert "Первый рецепт" in _card(reset_page.text)


def test_feedback_swipe_badges_are_hidden_until_drag_and_focus_is_restored() -> None:
    """P04: свайп-бейджи скрыты по умолчанию и проявляются при свайпе;
    после fetch-замены main фокус возвращается на карточку/действие без скачка скролла."""
    root = Path(__file__).resolve().parent.parent
    css = (root / "app" / "web" / "static" / "styles.css").read_text(encoding="utf-8")
    js = (root / "app" / "web" / "static" / "feedback.js").read_text(encoding="utf-8")
    template = (root / "app" / "web" / "templates" / "feedback.html").read_text(encoding="utf-8")

    badge = re.search(r"\.swipe-badge\s*\{([^}]*)\}", css)
    assert badge is not None
    assert "position: absolute" in badge.group(1)
    assert "opacity: 0" in badge.group(1)
    assert "pointer-events: none" in badge.group(1)

    card = re.search(r"\.feedback-card\s*\{([^}]*)\}", css)
    assert card is not None
    assert "position: relative" in card.group(1)
    assert "overflow: hidden" in card.group(1)
    assert ".feedback-card.is-like .swipe-like" in css
    assert ".feedback-card.is-dislike .swipe-dislike" in css
    assert "@media (prefers-reduced-motion: reduce)" in css
    assert '<span class="swipe-badge swipe-like" aria-hidden="true">' in template
    assert '<span class="swipe-badge swipe-dislike" aria-hidden="true">' in template

    assert "function focusAfterSwap(" in js
    assert re.search(r"setup\(\);\s*focusAfterSwap\(main\);", js)
    assert 'focus({ preventScroll: true })' in js
    assert 'setAttribute("tabindex", "-1")' in js


def test_rated_page_css_styles_rows_thumb_and_mobile_layout() -> None:
    """P09: «Мои оценки» — карточки-строки с миниатюрой и удобной мобильной раскладкой."""
    root = Path(__file__).resolve().parent.parent
    css = (root / "app" / "web" / "static" / "styles.css").read_text(encoding="utf-8")
    template = (root / "app" / "web" / "templates" / "feedback_rated.html").read_text(encoding="utf-8")

    assert 'class="feedback-list"' in template
    assert '<div class="feedback-thumb">' in template
    assert '<div class="photo-placeholder">Без фото</div>' in template
    assert 'class="feedback-row-actions"' in template
    for selector in (
        ".feedback-list",
        ".feedback-row",
        ".feedback-thumb",
        ".feedback-row-info",
        ".feedback-row-actions",
        ".feedback-verdict-like",
        ".feedback-verdict-dislike",
    ):
        assert selector in css

    row = re.search(r"\.feedback-row\s*\{([^}]*)\}", css)
    assert row is not None and "display: grid" in row.group(1)
    thumb = re.search(r"\.feedback-thumb\s*\{([^}]*)\}", css)
    assert thumb is not None
    assert "width: 120px" in thumb.group(1) and "height: 90px" in thumb.group(1)
    img = re.search(r"\.feedback-thumb img\s*\{([^}]*)\}", css)
    assert img is not None and "object-fit: cover" in img.group(1)
    placeholder = re.search(r"\.feedback-thumb \.photo-placeholder\s*\{([^}]*)\}", css)
    assert placeholder is not None
    assert "width: 100%" in placeholder.group(1) and "height: 100%" in placeholder.group(1)
    actions = re.search(r"\.feedback-row-actions button\s*\{([^}]*)\}", css)
    assert actions is not None and "min-height: 44px" in actions.group(1)
    assert 'grid-template-areas: "thumb info" "actions actions"' in css
    assert ".feedback-thumb { grid-area: thumb; width: 96px; height: 72px; }" in css


def test_feedback_photo_css_gives_image_and_placeholder_area() -> None:
    """P14: фото и заглушка «Без фото» в карточке /feedback занимают область 4:3, а не строку."""
    root = Path(__file__).resolve().parent.parent
    css = (root / "app" / "web" / "static" / "styles.css").read_text(encoding="utf-8")
    photo = re.search(r"\.feedback-photo\s*\{([^}]*)\}", css)
    assert photo is not None
    assert "width: 100%" in photo.group(1)
    assert "aspect-ratio: 4 / 3" in photo.group(1)
    assert "object-fit: cover" in photo.group(1)
    assert "border-radius: 12px" in photo.group(1)
    placeholder = re.search(r"\.feedback-photo\.photo-placeholder\s*\{([^}]*)\}", css)
    assert placeholder is not None
    assert "display: grid" in placeholder.group(1)
    assert "place-items: center" in placeholder.group(1)
    assert "text-align: center" in placeholder.group(1)


def test_feedback_actions_and_rated_titles_have_accessible_targets() -> None:
    """P30: кнопки оценки читаемые (≥15px), ссылки-заголовки «Мои оценки» — ≥24px."""
    root = Path(__file__).resolve().parent.parent
    css = (root / "app" / "web" / "static" / "styles.css").read_text(encoding="utf-8")
    actions = re.search(r"\.feedback-actions form button,\s*\.feedback-actions > \.btn\s*\{([^}]*)\}", css)
    assert actions is not None
    block = actions.group(1)
    size = re.search(r"font-size:\s*([.\d]+)rem", block)
    assert size is not None and float(size.group(1)) >= 0.9375
    assert "width: 100%" in block
    title = re.search(r"\.feedback-row-info h2 a\s*\{([^}]*)\}", css)
    assert title is not None
    assert "min-height: 44px" in title.group(1)
    assert "display: inline-flex" in title.group(1)


def test_reduced_motion_css_disables_spinner_and_transitions() -> None:
    """P28: при prefers-reduced-motion спиннер и transition стрелок/свайп-бейджа отключены."""
    root = Path(__file__).resolve().parent.parent
    css = (root / "app" / "web" / "static" / "styles.css").read_text(encoding="utf-8")
    blocks = re.findall(r"@media \(prefers-reduced-motion: reduce\)\s*\{(.*?)\n\}", css, re.S)
    assert blocks
    reduced = "\n".join(blocks)
    assert ".generation-spinner { animation: none; }" in reduced
    assert "animation-duration" not in reduced
    later = blocks[-1]
    for selector in (
        ".swipe-badge",
        ".feedback-card.is-dragging .swipe-badge",
        ".filters-caret",
        ".multiselect-caret",
    ):
        assert selector in later
    assert "transition: none" in later


def test_scoped_votes_advance_queue_and_all_view_does_not_repeat_them(client: TestClient) -> None:
    first = _seed_recipe(client, "Первый слот")
    second = _seed_recipe(client, "Второй слот")
    third = _seed_recipe(client, "Третий слот")
    first_page = client.get("/feedback?meal=uzhin")
    assert "Первый слот" in _card(first_page.text)

    voted = _post(client, "/feedback/vote", {
        "recipe_id": str(first), "verdict": "like", "meal_slot": "uzhin",
    })
    assert voted.status_code == 303
    assert voted.headers["location"] == "/feedback?meal=uzhin"

    next_page = client.get("/feedback?meal=uzhin")
    assert "Оценено 1 из 3 · ❤️ 1 · 👎 0" in next_page.text
    next_card = _card(next_page.text)
    assert "Второй слот" in next_card and "Первый слот" not in next_card

    selected = client.get(f"/feedback?meal=uzhin&recipe={first}")
    selected_card = _card(selected.text)
    assert "Ваша оценка для этого приёма: нравится" in selected_card
    assert _pressed(selected_card, "feedback-like") == "true"
    assert _pressed(selected_card, "feedback-dislike") == "false"

    assert _post(client, "/feedback/vote", {
        "recipe_id": str(second), "verdict": "dislike", "meal_slot": "uzhin",
    }).status_code == 303
    second_page = client.get("/feedback?meal=uzhin")
    assert "Оценено 2 из 3 · ❤️ 1 · 👎 1" in second_page.text
    assert "Третий слот" in _card(second_page.text)

    assert _post(client, "/feedback/vote", {
        "recipe_id": str(third), "verdict": "like", "meal_slot": "uzhin",
    }).status_code == 303
    done = client.get("/feedback?meal=uzhin")
    assert "Все рецепты оценены" in done.text
    assert "data-feedback-card" not in done.text
    assert "Оценено 3 из 3 · ❤️ 2 · 👎 1" in done.text
    assert "Мои оценки (3)" in done.text

    overall = client.get("/feedback")
    assert "Оценено 3 из 3 · ❤️ 2 · 👎 1" in overall.text
    assert "Все рецепты оценены" in overall.text
    assert "data-feedback-card" not in overall.text
