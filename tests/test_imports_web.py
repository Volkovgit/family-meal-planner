"""P2-06: импорт рецепта по ссылке из веб-интерфейса и «Мои рецепты».

Офлайн: сеть не используется — транспорт подменяется `httpx.MockTransport`
через `url_import.make_client`. Проверяются админ-режим, CSRF, валидация
ссылки (включая запрет внутренних адресов), сохранение в `needs_review`
и понятная ошибка при блокировке источника.
"""
from __future__ import annotations

import json
from collections.abc import Callable
from typing import Any
from urllib.parse import parse_qs, urlsplit

import httpx
import pytest
from fastapi.testclient import TestClient

from app.db.session import session_scope
from app.services.contracts import Recipe, SourceRef
from app.services.recipes import url_import
from app.services.recipes.service import CatalogService
from tests.test_web import client as client
from tests.test_web import factory, post

Handler = Callable[[httpx.Request], httpx.Response]


def _synthetic_page(title: str = "Овсяная каша по ссылке") -> bytes:
    ld: dict[str, Any] = {
        "@context": "https://schema.org",
        "@type": "Recipe",
        "name": title,
        "description": "<p>Простой завтрак из овсянки.</p>",
        "recipeYield": "2 порции",
        "totalTime": "PT20M",
        "recipeIngredient": ["Овсянка 100 г", "Молоко 150 мл"],
        "recipeInstructions": [{"@type": "HowToStep", "position": 1, "text": "Сварите кашу."}],
        "nutrition": {"calories": "120 кКал"},
    }
    html = (
        "<html><head><script type=\"application/ld+json\">"
        + json.dumps(ld, ensure_ascii=False)
        + "</script></head><body><h1>"
        + title
        + "</h1></body></html>"
    )
    return html.encode("utf-8")


def _mock_client(
    monkeypatch: pytest.MonkeyPatch, handler: Handler,
) -> list[str]:
    """Подменить HTTP-клиент импорта на MockTransport; вернуть список запрошенных URL."""
    requested: list[str] = []

    def wrapped(request: httpx.Request) -> httpx.Response:
        requested.append(str(request.url))
        return handler(request)

    transport = httpx.MockTransport(wrapped)

    def factory_client() -> httpx.Client:
        return httpx.Client(
            transport=transport, follow_redirects=True,
            headers={"User-Agent": url_import.USER_AGENT},
        )

    monkeypatch.setattr(url_import, "make_client", factory_client)
    return requested


def _admin(http: TestClient) -> None:
    http.cookies.set("mp_mode", "admin")


def _user(http: TestClient) -> None:
    http.cookies.delete("mp_mode")


def test_import_form_only_in_admin_mode(client: TestClient) -> None:
    _user(client)
    stub = client.get("/recipes/import")
    assert stub.status_code == 200
    assert "раздел администратора" in stub.text
    assert 'action="/recipes/import-url"' not in stub.text
    _admin(client)
    try:
        form = client.get("/recipes/import")
    finally:
        _user(client)
    assert form.status_code == 200
    assert 'action="/recipes/import-url"' in form.text
    assert 'name="csrf_token"' in form.text
    assert 'name="url"' in form.text
    assert "<title>Импорт рецепта по ссылке —" in form.text


def test_import_url_requires_admin_and_csrf(client: TestClient) -> None:
    _user(client)
    denied = post(client, "/recipes/import-url", {"url": "https://food.ru/recipes/r1"})
    assert denied.status_code == 403
    assert "только в режиме администратора" in denied.text
    _admin(client)
    try:
        # Без CSRF токена — отказ posted_form, до сети дело не доходит.
        no_csrf = client.post(
            "/recipes/import-url", content="url=https%3A%2F%2Ffood.ru%2Frecipes%2Fr1",
            headers={"Content-Type": "application/x-www-form-urlencoded"},
            follow_redirects=False,
        )
        assert no_csrf.status_code == 403
        assert "CSRF" in no_csrf.text
    finally:
        _user(client)


def test_import_url_saves_needs_review_recipe(
    client: TestClient, monkeypatch: pytest.MonkeyPatch,
) -> None:
    _mock_client(monkeypatch, lambda request: httpx.Response(
        200, content=_synthetic_page(),
        headers={"content-type": "text/html; charset=utf-8"},
    ))
    _admin(client)
    try:
        response = post(client, "/recipes/import-url", {"url": "https://food.ru/recipes/kasha-1"})
        assert response.status_code == 303, response.text
        location = response.headers["location"]
        recipe_id = int(parse_qs(urlsplit(location).query)["imported"][0])
        page = client.get(location)
        assert page.status_code == 200
        assert "Овсяная каша по ссылке" in page.text
        assert "сохранён в каталоге" in page.text
        catalog = client.get("/catalog?kind=recipe")
        assert catalog.status_code == 200
        assert "Овсяная каша по ссылке" in catalog.text
        assert "needs_review" in catalog.text
    finally:
        _user(client)
    with session_scope(factory(client)) as session:
        recipe = CatalogService(session).get_recipe(recipe_id)
        assert recipe.status == "needs_review"
        assert recipe.source.name == "food_ru"
        assert recipe.source.source_id == "kasha-1"
        assert recipe.source.url == "https://food.ru/recipes/kasha-1"
        assert recipe.title_ru == "Овсяная каша по ссылке"
    # «Мои рецепты» показывают карточку (она не демонстрационная).
    own = client.get("/my-recipes")
    assert own.status_code == 200
    assert "Овсяная каша по ссылке" in own.text


def test_import_url_blocked_source_gives_friendly_400(
    client: TestClient, monkeypatch: pytest.MonkeyPatch,
) -> None:
    _mock_client(monkeypatch, lambda request: httpx.Response(429, content=b"too many"))
    _admin(client)
    try:
        response = post(client, "/recipes/import-url", {"url": "https://food.ru/recipes/kasha-2"})
    finally:
        _user(client)
    assert response.status_code == 400
    assert "заблокировал загрузку" in response.text
    assert "Traceback" not in response.text
    assert "HTTP 429" not in response.text


def test_import_url_rejects_bad_links_without_network(
    client: TestClient, monkeypatch: pytest.MonkeyPatch,
) -> None:
    called = 0

    def fail_client() -> httpx.Client:
        nonlocal called
        called += 1
        return httpx.Client(transport=httpx.MockTransport(lambda request: httpx.Response(500)))

    monkeypatch.setattr(url_import, "make_client", fail_client)
    _admin(client)
    cases = [
        ("", "Укажите ссылку на рецепт"),
        ("ftp://food.ru/recipes/1", "только ссылки http:// и https://"),
        ("http://localhost/recipes/1", "локальных и внутренних адресов"),
        ("http://127.0.0.1/recipes/1", "локальных и внутренних адресов"),
        ("http://192.168.1.10/recipes/1", "локальных и внутренних адресов"),
        ("http://[::1]/recipes/1", "локальных и внутренних адресов"),
        ("https://food.ru/", "нет идентификатора рецепта"),
        ("https://food.ru/recipes/" + "a" * 3000, "Ссылка слишком длинная"),
    ]
    try:
        for url, expected in cases:
            response = post(client, "/recipes/import-url", {"url": url})
            assert response.status_code == 400, url
            assert expected in response.text, url
    finally:
        _user(client)
    assert called == 0


def test_import_url_rejects_page_without_recipe(
    client: TestClient, monkeypatch: pytest.MonkeyPatch,
) -> None:
    _mock_client(monkeypatch, lambda request: httpx.Response(
        200, content="<html><body><h1>Нет рецепта</h1></body></html>".encode(),
    ))
    _admin(client)
    try:
        response = post(client, "/recipes/import-url", {"url": "https://food.ru/recipes/empty-1"})
    finally:
        _user(client)
    assert response.status_code == 400
    assert "не найден рецепт" in response.text


def test_import_repeat_same_url_is_idempotent(
    client: TestClient, monkeypatch: pytest.MonkeyPatch,
) -> None:
    requested = _mock_client(monkeypatch, lambda request: httpx.Response(
        200, content=_synthetic_page("Повторяемая каша"),
    ))
    # resume: повторный импорт того же URL читает сохранённый артефакт без сети.
    monkeypatch.setattr("app.ingestion.fetch.time.sleep", lambda _s: None)
    _admin(client)
    try:
        first = post(client, "/recipes/import-url", {"url": "https://food.ru/recipes/repeat-1"})
        assert first.status_code == 303, first.text
        second = post(client, "/recipes/import-url", {"url": "https://food.ru/recipes/repeat-1"})
        assert second.status_code == 303, second.text
    finally:
        _user(client)
    assert first.headers["location"] == second.headers["location"]
    assert len(requested) == 1
    with session_scope(factory(client)) as session:
        stored = [
            recipe for recipe in CatalogService(session).list_recipes()
            if recipe.source.source_id == "repeat-1"
        ]
        assert len(stored) == 1
        assert stored[0].status == "needs_review"


def test_my_recipes_excludes_demo_cards(client: TestClient) -> None:
    with session_scope(factory(client)) as session:
        catalog = CatalogService(session)
        demo = catalog.add_recipe(Recipe(
            id=0, revision=1, status="needs_review", title_ru="Демо-карточка",
            source=SourceRef(name="synthetic", source_id="demo-1"),
        ))
        assert demo.is_demo
        own = catalog.add_recipe(Recipe(
            id=0, revision=1, status="needs_review", title_ru="Моя карточка",
            source=SourceRef(name="manual", source_id="my-1"),
        ))
        assert not own.is_demo
    page = client.get("/my-recipes")
    assert page.status_code == 200
    assert "Моя карточка" in page.text
    assert "Демо-карточка" not in page.text
