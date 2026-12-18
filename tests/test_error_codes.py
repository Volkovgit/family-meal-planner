"""P1-07: понятные коды ошибок для кривых URL-параметров и недоступного геокодера.

Проверяем:
- `GET /recipes/abc` → 404 «Рецепт не найден», а не 422 «Проверьте параметры»;
- `/recipes/0`, `/recipes/-1`, `/recipes/99999` → 404;
- `GET /menu` без `id` → 404 с подсказкой; `GET /menu?id=abc` → 404;
- `/preview` и `/shopping` без `id` / с `id=abc` → 400/404 с понятным текстом (не 422/500);
- `/catalog?offset=мусор` → 400, `/catalog?week=мусор` и `/start?week=мусор` — без 500;
- `POST /stores/find` при недоступном MCP (таймаут/сеть) → 503 + `Retry-After` и текст
  про ручной ввод; при ответе «магазины не найдены» → 400; сырой текст внешнего
  ответа и «внутренняя ошибка» в UI не попадают;
- `error.html`: нет `javascript:`-ссылок, есть ссылки на `/start` и `/recipes`,
  без stack trace.
"""
from __future__ import annotations

from collections.abc import Iterator
from pathlib import Path
from typing import Any
from urllib.parse import urlencode

import httpx
import pytest
from fastapi.testclient import TestClient

from app import main
from app.config import DEFAULTS, Settings
from app.services.prices.lenta_mcp import LentaMcpClient, LentaMcpError
from app.web.routes import pages

Fields = dict[str, str]


def post(client: TestClient, path: str, data: Fields) -> Any:
    values: Fields = {"csrf_token": client.cookies.get("mp_csrf", ""), **data}
    return client.post(
        path, content=urlencode(values),
        headers={"Content-Type": "application/x-www-form-urlencoded"}, follow_redirects=False,
    )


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


def _error_page(response: httpx.Response, status: int) -> str:
    assert response.status_code == status, response.text
    assert response.headers["content-type"].startswith("text/html")
    body = response.text
    # Страница ошибки — вёрстка error.html, а не stack trace / голый текст.
    assert "Traceback" not in body and "Internal Server Error" not in body
    assert 'id="error-message"' in body and 'role="alert"' in body
    assert 'data-error-message' in body
    return body


# ------------------------------------------------------------------ /recipes/{recipe_id}


def test_non_numeric_recipe_id_is_404_recipe_not_found(client: TestClient) -> None:
    body = _error_page(client.get("/recipes/abc", follow_redirects=False), 404)
    assert "<h1>Не найдено</h1>" in body
    assert "Рецепт не найден" in body
    assert "Проверьте параметры страницы" not in body


@pytest.mark.parametrize("value", ["abc", "%3Cscript%3Ealert(1)%3C/script%3E", "1.5", "abc/def"])
def test_any_bad_recipe_path_is_404_without_echo(client: TestClient, value: str) -> None:
    response = client.get(f"/recipes/{value}", follow_redirects=False)
    assert response.status_code == 404, response.text
    body = response.text
    assert "Traceback" not in body and 'id="error-message"' in body
    # Введённый текст в страницу не эхом (E2E-05): только общий текст 404.
    assert "alert(1)" not in body and "&lt;script&gt;" not in body
    assert "<h1>Не найдено</h1>" in body


@pytest.mark.parametrize("recipe_id", ["0", "-1", "99999"])
def test_missing_recipe_ids_are_404(client: TestClient, recipe_id: str) -> None:
    body = _error_page(client.get(f"/recipes/{recipe_id}", follow_redirects=False), 404)
    assert "Рецепт не найден" in body


def test_post_to_bad_recipe_path_is_404_html(client: TestClient) -> None:
    """POST на `/recipes/abc`: маршрут `GET /recipes/{id}` не совпадает по методу → 405
    (HTML-страница ошибки, без stack trace и без 422)."""
    response = post(client, "/recipes/abc", {})
    assert response.status_code in {404, 405}, response.text
    assert response.headers["content-type"].startswith("text/html")
    assert "Traceback" not in response.text


# ------------------------------------------------------------------ /menu, /preview, /shopping


def test_menu_without_id_is_404_with_hint(client: TestClient) -> None:
    body = _error_page(client.get("/menu", follow_redirects=False), 404)
    assert "Меню не выбрано" in body and "Новое меню" in body
    assert 'href="/start"' in body and 'href="/recipes"' in body
    assert "Проверьте параметры страницы" not in body


@pytest.mark.parametrize("value", ["abc", "<script>alert(1)</script>"])
def test_menu_with_non_numeric_id_is_404_without_echo(client: TestClient, value: str) -> None:
    body = _error_page(client.get("/menu", params={"id": value}, follow_redirects=False), 404)
    assert "Не найдено" in body
    if "<" in value:
        assert value not in body and "&lt;script&gt;" not in body


@pytest.mark.parametrize("path", ["/preview", "/plan?id=abc", "/shopping?id=abc"])
def test_missing_or_bad_plan_id_query_is_400_with_links(client: TestClient, path: str) -> None:
    body = _error_page(client.get(path, follow_redirects=False), 400)
    assert "Проверьте адрес страницы" in body
    assert 'href="/start"' in body and 'href="/recipes"' in body
    assert "Проверьте параметры страницы или вернитесь к планированию недели" not in body


def test_shopping_without_id_without_active_menu_is_redirect_not_422(client: TestClient) -> None:
    """`/shopping` без `id` — не ошибка параметров: страница сама уводит на анкету/главную."""
    response = client.get("/shopping", follow_redirects=False)
    assert response.status_code in {302, 303, 307}, response.status_code
    assert "Проверьте параметры страницы" not in response.text


@pytest.mark.parametrize("path", ["/catalog?offset=мусор&week=мусор", "/start?week=мусор"])
def test_bad_query_values_never_give_500(client: TestClient, path: str) -> None:
    response = client.get(path, follow_redirects=False)
    assert response.status_code < 500, response.text
    assert "Traceback" not in response.text


def test_non_address_query_parameter_keeps_generic_422(client: TestClient) -> None:
    """Неадресный query-параметр (`offset` у каталога) остаётся общим 422, а не «адресом»."""
    response = client.get("/catalog", params={"offset": "abc"}, follow_redirects=False)
    assert response.status_code == 422, response.text
    body = response.text
    assert "Traceback" not in body
    assert "Проверьте адрес страницы" not in body


def test_menu_id_abc_returns_404_not_422(client: TestClient) -> None:
    response = client.get("/menu?id=abc", follow_redirects=False)
    assert response.status_code == 404
    assert "Проверьте параметры страницы" not in response.text


# ------------------------------------------------------------------ error.html


def test_error_page_has_links_and_no_javascript(client: TestClient) -> None:
    body = _error_page(client.get("/unknown-route", follow_redirects=False), 404)
    assert "javascript:" not in body
    actions = body.split('<div class="actions">', 1)[1].split("</div>", 1)[0]
    assert '<a class="btn" href="/start">На главную</a>' in actions
    assert '<a class="btn secondary" href="/recipes">Рецепты</a>' in actions


# ------------------------------------------------------------------ POST /stores/find


def _fake_mcp(monkeypatch: pytest.MonkeyPatch, failure: Exception) -> None:
    async def initialize(self: LentaMcpClient) -> dict[str, Any]:
        raise failure

    monkeypatch.setattr(LentaMcpClient, "initialize", initialize)


def test_find_stores_unavailable_mcp_is_503_with_manual_hint(
    client: TestClient, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture,
) -> None:
    _fake_mcp(monkeypatch, LentaMcpError("MCP недоступен после 3 попыток: ConnectError"))
    with caplog.at_level("WARNING"):
        response = post(client, "/stores/find", {"address": "Москва, Тверская 1"})
    body = _error_page(response, 503)
    assert "Сервис поиска магазинов временно недоступен. Введите точку вручную." in body
    assert response.headers.get("retry-after") == "30"
    assert "внутренняя ошибка" not in body.casefold()
    assert "ConnectError" not in body and "попыток" not in body
    # Деталь ушла в лог, а не в UI.
    assert any("MCP не ответил" in record.getMessage() for record in caplog.records)


def test_find_stores_address_not_found_is_400_without_raw_details(
    client: TestClient, monkeypatch: pytest.MonkeyPatch,
) -> None:
    _fake_mcp(monkeypatch, LentaMcpError("по адресу «Москва, Тверская 1» магазины не найдены"))
    response = post(client, "/stores/find", {"address": "Москва, Тверская 1"})
    body = _error_page(response, 400)
    assert "По адресу «Москва, Тверская 1» магазины не найдены" in body
    assert "введите точку вручную" in body
    assert "Не удалось выполнить действие" in body


def test_find_stores_ungeocodable_address_is_400(client: TestClient, monkeypatch: pytest.MonkeyPatch) -> None:
    _fake_mcp(monkeypatch, LentaMcpError("адрес не разрешён: адрес не геокодируется"))
    response = post(client, "/stores/find", {"address": "ничтожный адрес"})
    body = _error_page(response, 400)
    assert "магазины не найдены" in body
    assert "внутренняя ошибка" not in body.casefold()


def test_find_stores_without_address_or_coordinates_is_400(client: TestClient) -> None:
    response = post(client, "/stores/find", {"address": "   "})
    body = _error_page(response, 400)
    assert "Укажите адрес словами или пару координат" in body


def test_find_stores_with_bad_coordinates_is_400(client: TestClient) -> None:
    response = post(client, "/stores/find", {"latitude": "abc", "longitude": "37.6"})
    body = _error_page(response, 400)
    assert "Укажите адрес словами или пару координат" in body
    assert "Traceback" not in body
