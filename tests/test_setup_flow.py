"""P1-06/P1-11: `/setup` → `/start` — сохранение семьи, подсказки, поиск продуктов.

Проверяем:
- `POST /setup` → 303 на `/setup?saved=1` (без сессии), GET показывает плашку
  «Семья сохранена» (`role="status"`) и кнопку «Составить меню» → `/start`;
- `/setup` без `saved=1` плашку не показывает; ошибка формы — без плашки;
- пояснение о связи настроек семьи и `/start`; ссылки «К планированию» и
  «К новому расчёту» (`error.html`) ведут на `/start`, а не на `/#new-calculation`;
- `/start`: подсказка-диапазон ккал связана с полем через `aria-describedby`,
  у перекусов — понятная подпись лимита;
- `ingredient_picker`: поле поиска `<input type="search">` без `required`,
  счётчик «Показано N из M», `<details>` категорий свёрнут по умолчанию;
- после «Сохранить семью» `/start` предзаполнен участниками, ккал, продуктами
  и аллергенами профиля (P0-01 + P1-06).
"""
from __future__ import annotations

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
from app.services.allergens import label as allergen_label
from app.services.profile.service import ProfileService
from app.services.recipes.seed_tools import seed
from app.services.recipes.service import CatalogService
from app.web.routes import pages
from tests.factories import make_ingredient
from tests.test_web import FormReader

Fields = dict[str, str | list[str]]


def _seed_catalog(client: TestClient) -> None:
    """Минимальный каталог: техника из seed + два продукта для пикера."""
    with session_scope(factory(client)) as session:
        seed(session)
        catalog = CatalogService(session)
        for ingredient_id, name in ((1, "Молоко 1%"), (2, "Миндаль нарезанный")):
            catalog.add_ingredient(make_ingredient(
                id=ingredient_id, name=name, composition_reviewed=True,
            ))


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
        _seed_catalog(http)
        yield http


def factory(client: TestClient) -> sessionmaker[Session]:
    return cast(sessionmaker[Session], cast(FastAPI, client.app).state.session_factory)


def post(client: TestClient, path: str, data: Fields) -> Any:
    values: Fields = {"csrf_token": client.cookies.get("mp_csrf", ""), **data}
    return client.post(path, content=urlencode(values, doseq=True),
                       headers={"Content-Type": "application/x-www-form-urlencoded"},
                       follow_redirects=False)


def _form_fields(html: str, action: str) -> Fields:
    """Поля формы из HTML как есть (с `csrf_token`) — для отправки как есть."""
    reader = FormReader(action)
    reader.feed(html)
    data: Fields = {}
    for name, values in reader.fields.items():
        data[name] = values if len(values) > 1 else values[0]
    return data


def _setup_payload(client: TestClient, **updates: object) -> Fields:
    """Заполненная форма `/setup`: семья, ограничения, инструменты."""
    response = client.get("/setup")
    assert response.status_code == 200
    data = _form_fields(response.text, "/setup")
    data.pop("available_tool_ids", None)
    data.update({
        "version": "0",
        "member_id": ["mama", "papa"],
        "member_label": ["Мама", "Папа"],
        "member_kcal": ["1900", "2600"],
        "restrictions_answer": "specified",
        "allergen_exclusions": "молоко, орехи",
        "tools_answer": "specified",
        "available_tool_ids": ["stove", "pot"],
        "no_repeat_days": "4",
    })
    data.update(cast(Fields, updates))
    return data


def _redirect_response(client: TestClient) -> Any:
    return post(client, "/setup", _setup_payload(client))


# ------------------------------------------------------------------ /setup → saved


def test_setup_save_redirects_to_saved_and_shows_status_with_start_link(client: TestClient) -> None:
    """P1-11: сохранение остаётся в настройках с `?saved=1` и плашкой `role=status`."""
    response = _redirect_response(client)
    assert response.status_code == 303, response.text
    assert response.headers["location"] == "/setup?saved=1"

    page = client.get(response.headers["location"])
    assert page.status_code == 200
    text = page.text
    assert 'id="setup-saved"' in text and 'role="status"' in text
    assert "Семья сохранена." in text
    assert "Новые расчёты будут использовать эти настройки" in text
    block = text.split('id="setup-saved"', 1)[1].split("</div>\n</div>", 1)[0]
    assert 'href="/start"' in block and "Составить меню" in block
    # Профиль действительно сохранён.
    with session_scope(factory(client)) as session:
        profile = ProfileService(session).get_profile()
    assert profile is not None
    assert [(m.label, m.kcal_target) for m in profile.members] == [
        ("Мама", Decimal("1900")), ("Папа", Decimal("2600")),
    ]
    assert profile.allergen_exclusions == ["молоко", "орехи"]


def test_setup_without_saved_param_shows_no_confirmation(client: TestClient) -> None:
    """Без `saved=1` плашки нет; подтверждение только из строки запроса (без сессии)."""
    plain = client.get("/setup")
    assert plain.status_code == 200
    assert 'id="setup-saved"' not in plain.text
    assert "Семья сохранена." not in plain.text
    assert client.get("/setup?saved=0").text.count("Семья сохранена.") == 0
    other = client.get("/setup?saved=yes")
    assert 'id="setup-saved"' not in other.text


def test_setup_error_page_has_no_saved_banner(client: TestClient) -> None:
    """Ошибка формы — 400 и `role=alert`, плашки «Семья сохранена» нет."""
    payload = _setup_payload(client, member_kcal=["0", "2600"])
    response = post(client, "/setup", payload)
    assert response.status_code == 400
    assert 'id="setup-saved"' not in response.text
    assert "Семья сохранена." not in response.text
    assert 'role="alert"' in response.text


def test_setup_explains_relation_with_start_and_planning_link(client: TestClient) -> None:
    """P1-11: пояснение про `/start` и «К планированию» → `/start` (без `/#new-calculation`)."""
    page = client.get("/setup")
    text = page.text
    assert "Настройки семьи применяются к каждому новому расчёту" in text
    assert "можно дополнительно исключить продукты на один период" in text
    actions = text.split('<div class="actions">', 1)[1].split("</div>", 1)[0]
    assert '<a href="/start">К планированию</a>' in actions
    assert "/#new-calculation" not in text


def test_error_page_new_calculation_link_points_to_start(client: TestClient) -> None:
    """P1-11: «К новому расчёту» в `error.html` ведёт на `/start`, а не на несуществующий якорь."""
    response = client.get("/unknown-route", follow_redirects=False)
    assert response.status_code == 404
    body = response.text
    assert 'href="/start">К новому расчёту</a>' in body
    assert "/#new-calculation" not in body
    target = client.get("/start")
    assert target.status_code == 200 and "<h1>Составим меню для семьи</h1>" in target.text


# ------------------------------------------------------------------ /start: подсказки


def test_start_kcal_hint_is_linked_to_field_via_aria_describedby(client: TestClient) -> None:
    """P1-06: ориентиры по ккал — `small` с `id`, поле ссылается через `aria-describedby`."""
    text = client.get("/start").text
    assert 'id="kcal-hint"' in text
    assert "взрослому обычно 1800–2500" in text
    assert "ребёнку 3–7 лет — 1200–1600" in text
    assert "Приложение норму не назначает" in text
    assert 'aria-describedby="kcal-hint"' in text
    # Подсказка относится ко всем строкам участников, в т.ч. добавленным JS.
    assert text.count('name="member_kcal"') == text.count('aria-describedby="kcal-hint"')


def test_start_snack_limit_is_explained_next_to_field(client: TestClient) -> None:
    """P1-06: «Перекусы: лимит калорий на один перекус на человека» и подпись значения 150."""
    text = client.get("/start?mode=advanced").text
    assert 'id="snack-hint"' in text
    assert "Перекусы: лимит калорий на один перекус на человека" in text
    assert "150 ккал — лёгкий перекус" in text
    assert 'aria-describedby="snack-hint"' in text
    assert 'value="150"' in text


def test_start_member_kcal_error_points_to_error_text(client: TestClient) -> None:
    """P0-04 + P1-06: при ошибке ккал `aria-describedby` указывает на текст ошибки (P0-04),
    подсказка-диапазон остаётся на странице рядом с блоком участников."""
    response = post(client, "/start", {
        "member_id": [""], "member_label": ["Даша"], "member_kcal": ["0"], "duration_days": "7",
    })
    assert response.status_code == 400
    assert 'aria-invalid="true" aria-describedby="err-member_kcal-0"' in response.text
    assert 'id="err-member_kcal-0"' in response.text
    assert 'id="kcal-hint"' in response.text
    assert "Приложение норму не назначает" in response.text


# ------------------------------------------------------------------ пикер продуктов


def test_ingredient_picker_has_search_counter_and_collapsed_details(client: TestClient) -> None:
    """P1-06: поиск продукта, счётчик «Показано N из M», `<details>` свёрнуты, подпись."""
    text = client.get("/setup").text
    assert 'type="search"' in text
    assert 'data-ingredient-filter="excluded_ingredient_ids"' in text
    assert 'data-ingredient-filter="dislikes"' in text
    assert 'data-ingredient-count="excluded_ingredient_ids"' in text
    assert 'data-ingredient-options="excluded_ingredient_ids"' in text
    # Поле поиска — не часть отправляемой формы: без `name`, не `required`.
    search_inputs = [chunk for chunk in text.split("<input")[1:] if 'type="search"' in chunk.split(">", 1)[0]]
    assert search_inputs
    assert all('name="' not in chunk.split(">", 1)[0] for chunk in search_inputs)
    assert all("required" not in chunk.split(">", 1)[0] for chunk in search_inputs)
    # Подпись и инструкция.
    assert "Отметьте продукты, которые нельзя есть (аллергии, нелюбимые)" in text
    assert "Поиск продукта" in text
    # <details> без open: категории свёрнуты по умолчанию.
    assert '<details class="ingredient-options">' in text
    assert "<summary>Выбрать отдельные продукты" in text
    assert "<details open" not in text
    # Счётчик «Показано N из M» в server-rendered виде: 2 продукта в каталоге.
    assert "Показано 2 из 2" in text
    # Подписи продуктов — в `data-search` для поиска без учёта регистра и «ё».
    assert 'data-search="молоко 1%"' in text and 'data-search="миндаль нарезанный"' in text


def test_start_picker_has_search_and_collapsed_details(client: TestClient) -> None:
    """На `/start` тот же пикер с поиском и счётчиком продуктов каталога."""
    text = client.get("/start?mode=advanced").text
    assert 'type="search"' in text
    assert 'data-ingredient-filter="excluded_ingredient_ids"' in text
    assert 'data-ingredient-count="excluded_ingredient_ids" data-total="2"' in text
    assert "Показано 2 из 2" in text
    assert "<details open" not in text


def test_forms_js_has_ingredient_filter_handler(client: TestClient) -> None:
    """JS-фильтр чекбоксов в `forms.js` и его вызов при вводе (без JS список раскрыт)."""
    script = client.get("/static/forms.js").text
    assert "function filterIngredients" in script
    assert "[data-ingredient-filter]" in script
    assert "Показано ${shown} из ${total}" in script
    # Прежние обработчики на месте (не откатили чужие правки).
    assert "function applyMenuPreset" in script
    assert "function markRestrictions" in script


# ------------------------------------------------------------------ /setup → /start: перенос


def test_start_is_prefilled_from_saved_setup(client: TestClient) -> None:
    """P1-06/P0-01: после «Сохранить семью» `/start` показывает семью, ккал, продукты и аллергены."""
    response = post(client, "/setup", _setup_payload(
        client, excluded_ingredient_ids=["1"], dislikes=["2"],
    ))
    assert response.status_code == 303 and response.headers["location"] == "/setup?saved=1"

    start = client.get("/start?mode=advanced")
    assert start.status_code == 200
    text = start.text
    assert 'value="Мама"' in text and 'value="Папа"' in text
    assert 'value="1900"' in text and 'value="2600"' in text
    assert "Из настроек семьи:" in text
    assert "Мама — 1900 ккал" in text and "Папа — 2600 ккал" in text
    assert "исключено продуктов: 1" in text
    assert "аллергены: " + ", ".join(allergen_label(code) for code in ("milk", "tree_nuts")) in text
    assert 'aria-describedby="kcal-hint"' in text


def test_setup_tools_and_members_persist_after_round_trip(client: TestClient) -> None:
    """Повторный GET `/setup?saved=1` показывает сохранённые значения (не пустую форму)."""
    payload = _setup_payload(client)
    assert post(client, "/setup", payload).status_code == 303
    page = client.get("/setup?saved=1")
    assert page.status_code == 200
    text = page.text
    assert 'value="Мама"' in text and 'value="1900"' in text
    assert 'name="allergen_exclusions" value="молоко, орехи"' in text
    assert 'name="available_tool_ids" value="stove" checked' in text
    assert 'id="setup-saved"' in text
