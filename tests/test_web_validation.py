"""P0-04: валидация `/start` и `/setup` — лимиты, ошибки у поля, сохранение ввода.

Проверяем: 400 с перерисовкой формы (а не общая `error.html`), сообщение у
поля (`role="alert"`, `aria-invalid`, `aria-describedby`), сохранение введённых
значений (участники, продукты, инструменты), XSS-экранирование и отсутствие
созданного плана/черновика при ошибке.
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
from sqlalchemy import func, select
from sqlalchemy.orm import Session, sessionmaker

from app import main
from app.config import DEFAULTS, Settings
from app.db.models import PlanRow
from app.db.session import session_scope
from app.services.profile.service import ProfileService
from app.web.routes import pages
from tests.test_web import FormReader
from tests.test_web_start import _two_members, seed_catalog

Fields = dict[str, str | list[str]]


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


def _plans(client: TestClient) -> int:
    with session_scope(factory(client)) as session:
        return int(session.scalar(select(func.count(PlanRow.id))) or 0)


def _setup_payload(client: TestClient, **updates: object) -> Fields:
    """Заполненная форма `/setup`: семья, ограничения, инструменты, адрес."""
    response = client.get("/setup")
    assert response.status_code == 200
    reader = FormReader("/setup")
    reader.feed(response.text)
    data: Fields = {name: values if len(values) > 1 else values[0]
                    for name, values in reader.fields.items() if name != "csrf_token"}
    data.pop("available_tool_ids", None)
    data.update({
        "member_id": ["anna", "boris"],
        "member_label": ["Анна", "Борис"],
        "member_kcal": ["1800", "2400"],
        "restrictions_answer": "specified",
        "excluded_ingredient_ids": ["1"],
        "dislikes": ["2"],
        "allergen_exclusions": "молоко",
        "diet": "vegetarian",
        "tools_answer": "specified",
        "available_tool_ids": ["stove", "pot"],
        "no_repeat_days": "4",
        "address": "Москва, Тверская 1",
        "latitude": "55.75",
        "longitude": "37.61",
    })
    data.update(cast(Fields, updates))
    return data


# ------------------------------------------------------------------ /start


def test_start_huge_kcal_returns_400_form_with_saved_input_and_no_plan(client: TestClient) -> None:
    """P0-04: 999999999999999999999999 ккал → 400, форма с вводом, план не создан."""
    seed_catalog(client)
    response = post(client, "/start", {
        **_two_members(), "duration_days": "7",
        "member_label": ["Даша", "Саша"],
        "member_kcal": ["2000", "999999999999999999999999"],
        "excluded_ingredient_ids": ["1"],
        "max_total_min": "45", "budget_mode": "economy",
    })
    assert response.status_code == 400
    body = response.text
    assert "Калорийность должна быть от 1 до 20000 ккал" in body
    assert 'name="member_label"' in body and 'name="member_kcal"' in body
    # Ошибка у поля второй строки (индекс 1): role=alert + aria-invalid/aria-describedby.
    assert 'id="err-member_kcal-1"' in body
    assert 'aria-describedby="err-member_kcal-1"' in body
    assert 'role="alert"' in body and 'aria-invalid="true"' in body
    # Введённые значения сохранены, в т.ч. валидная первая строка и настройки.
    assert 'value="Даша"' in body and 'value="2000"' in body and 'value="Саша"' in body
    assert 'value="999999999999999999999999"' in body
    assert 'name="excluded_ingredient_ids" value="1" checked' in body
    assert 'value="economy" required checked' in body
    assert 'name="max_total_min" type="number" min="1" max="1440" step="1" value="45"' in body
    assert "<h1>Не удалось выполнить действие</h1>" not in body
    assert _plans(client) == 0


def test_start_negative_kcal_returns_400_with_field_error(client: TestClient) -> None:
    seed_catalog(client)
    response = post(client, "/start", {
        "member_id": [""], "member_label": ["Даша"], "member_kcal": ["-100"], "duration_days": "7",
    })
    assert response.status_code == 400
    assert "Калорийность должна быть от 1 до 20000 ккал" in response.text
    assert 'aria-invalid="true"' in response.text
    assert 'value="Даша"' in response.text and _plans(client) == 0


def test_start_empty_form_returns_400_with_members_errors(client: TestClient) -> None:
    seed_catalog(client)
    response = post(client, "/start", {
        "member_id": [""], "member_label": [""], "member_kcal": [""], "duration_days": "7",
    })
    assert response.status_code == 400
    assert "Укажите имя и калорийность" in response.text
    assert 'id="err-member_label-0"' in response.text
    assert 'id="err-member_kcal-0"' in response.text
    assert 'name="member_label"' in response.text
    assert _plans(client) == 0


def test_start_xss_and_long_label_are_rejected_and_escaped(client: TestClient) -> None:
    """P0-04: `<img onerror=…>` с ошибкой рядом — 400 и экранирование; длинное имя — 400."""
    seed_catalog(client)
    xss = "<img src=x onerror=alert(1)>"
    response = post(client, "/start", {
        "member_id": [""], "member_label": [xss], "member_kcal": ["0"], "duration_days": "7",
    })
    assert response.status_code == 400
    assert "<img src=x" not in response.text
    assert "&lt;img src=x onerror=alert(1)&gt;" in response.text
    assert "Калорийность должна быть от 1 до 20000 ккал" in response.text
    assert "aria-invalid" in response.text
    assert _plans(client) == 0

    long_label = "А" * 81
    response = post(client, "/start", {
        "member_id": [""], "member_label": [long_label], "member_kcal": ["2000"], "duration_days": "7",
    })
    assert response.status_code == 400
    assert "Имя участника должно быть от 1 до 80 символов" in response.text
    assert 'id="err-member_label-0"' in response.text
    assert _plans(client) == 0

    ok = post(client, "/start", {
        "member_id": [""], "member_label": ["А" * 80], "member_kcal": ["2000"], "duration_days": "7",
    })
    assert ok.status_code == 303, ok.text
    with session_scope(factory(client)) as session:
        assert session.scalar(select(func.count(PlanRow.id))) == 1


@pytest.mark.parametrize(("field", "value", "message"), [
    ("max_total_min", "abc", "Время готовки"),
    ("cook_servings", "100", "Число порций"),
    ("difficulty", "expert", "сложность блюд"),
    ("budget_mode", "premium", "уровень бюджета"),
])
def test_start_extended_field_error_redraws_form_with_input(
    client: TestClient, field: str, value: str, message: str,
) -> None:
    seed_catalog(client)
    response = post(client, "/start", {
        **_two_members(), "duration_days": "31", field: value,
        "excluded_ingredient_ids": ["2"],
    })
    assert response.status_code == 400
    body = response.text
    assert message in body
    assert "<h1>Не удалось выполнить действие</h1>" not in body
    assert 'value="Даша"' in body and 'value="2000"' in body
    assert 'name="excluded_ingredient_ids" value="2" checked' in body
    assert 'value="31" required checked' in body
    assert "role=\"alert\"" in body and "aria-invalid=\"true\"" in body
    assert _plans(client) == 0


def test_start_snack_and_allergen_errors_are_inline(client: TestClient) -> None:
    seed_catalog(client)
    snack = post(client, "/start", {
        **_two_members(), "duration_days": "7", "add_snacks": "1", "snacks_per_day": "9",
        "snack_max_kcal": "150",
    })
    assert snack.status_code == 400
    assert "Число перекусов должно быть целым от 1 до 3" in snack.text
    assert 'id="err-snacks_per_day"' in snack.text
    assert 'data-snack-settings>' in snack.text or 'data-snack-settings' in snack.text

    kcal = post(client, "/start", {
        **_two_members(), "duration_days": "7", "add_snacks": "1", "snacks_per_day": "1",
        "snack_max_kcal": "50000",
    })
    assert kcal.status_code == 400
    assert "Лимит калорий одного перекуса" in kcal.text
    assert "50000" in kcal.text

    allergen = post(client, "/start", {
        **_two_members(), "duration_days": "7", "allergen_exclusions": "киви",
    })
    assert allergen.status_code == 400
    assert "Не распознан аллерген" in allergen.text
    assert 'id="err-allergen_exclusions"' in allergen.text
    assert 'value="киви"' in allergen.text
    assert 'value="Даша"' in allergen.text

    too_long = post(client, "/start", {
        **_two_members(), "duration_days": "7", "allergen_exclusions": "молоко, " * 20,
    })
    assert too_long.status_code == 400
    assert "не длиннее 100 символов" in too_long.text
    assert _plans(client) == 0


# ------------------------------------------------------------------ /setup


def test_setup_invalid_kcal_redraws_form_with_checked_products(client: TestClient) -> None:
    """P0-04: 0 ккал на `/setup` → 400 с ошибкой у поля и сохранёнными чекбоксами."""
    seed_catalog(client)
    response = post(client, "/setup", _setup_payload(client, member_kcal=["0", "2400"]))
    assert response.status_code == 400
    body = response.text
    assert "Калорийность должна быть от 1 до 20000 ккал" in body
    assert "<h1>Не удалось выполнить действие</h1>" not in body
    assert 'id="err-member_kcal-0"' in body
    assert 'aria-invalid="true"' in body and 'role="alert"' in body
    # Введённые значения и 200+ чекбоксов не потеряны.
    assert 'value="Анна"' in body and 'value="0"' in body and 'value="Борис"' in body
    assert 'name="excluded_ingredient_ids" value="1" checked' in body
    assert 'name="dislikes" value="2" checked' in body
    assert 'name="available_tool_ids" value="stove" checked' in body
    assert 'name="allergen_exclusions" value="молоко"' in body
    assert 'name="diet" value="vegetarian"' in body
    assert 'name="address" autocomplete="street-address" value="Москва, Тверская 1"' in body
    with session_scope(factory(client)) as session:
        assert ProfileService(session).get_profile() is None


def test_setup_empty_name_and_huge_kcal_are_inline_errors(client: TestClient) -> None:
    seed_catalog(client)
    empty = post(client, "/setup", _setup_payload(client, member_label=["", "Борис"]))
    assert empty.status_code == 400
    assert "Укажите имя участника" in empty.text
    assert 'id="err-member_label-0"' in empty.text
    assert 'name="excluded_ingredient_ids" value="1" checked' in empty.text

    huge = post(client, "/setup", _setup_payload(client, member_kcal=["1800", "9" * 40]))
    assert huge.status_code == 400
    assert "Калорийность должна быть от 1 до 20000 ккал" in huge.text
    assert 'name="excluded_ingredient_ids" value="1" checked' in huge.text
    with session_scope(factory(client)) as session:
        assert ProfileService(session).get_profile() is None


@pytest.mark.parametrize(("updates", "field_id", "message"), [
    ({"latitude": "999"}, "err-latitude", "Широта должна быть числом от -90 до 90"),
    ({"longitude": "999"}, "err-longitude", "Долгота должна быть числом от -180 до 180"),
    ({"latitude": "abc"}, "err-latitude", "Широта должна быть числом от -90 до 90"),
    ({"allergen_exclusions": "молоко, " * 20}, "err-allergen_exclusions", "не длиннее 100 символов"),
    ({"diet": "в" * 51}, "err-diet", "не длиннее 50 символов"),
    ({"no_repeat_days": "99"}, "err-no_repeat_days", "от 2 до 14"),
])
def test_setup_field_specific_errors_keep_input(
    client: TestClient, updates: Fields, field_id: str, message: str,
) -> None:
    """P0-04: координаты/аллергены/диета/повторы → 400 с указанием поля и вводом."""
    seed_catalog(client)
    response = post(client, "/setup", _setup_payload(client, **updates))
    assert response.status_code == 400
    body = response.text
    assert message in body
    assert f'id="{field_id}"' in body
    assert f'aria-describedby="{field_id}"' in body
    assert 'name="excluded_ingredient_ids" value="1" checked' in body
    assert 'name="available_tool_ids" value="stove" checked' in body
    with session_scope(factory(client)) as session:
        assert ProfileService(session).get_profile() is None


def test_setup_missing_restrictions_answer_is_inline_error(client: TestClient) -> None:
    seed_catalog(client)
    response = post(client, "/setup", _setup_payload(client, restrictions_answer=""))
    assert response.status_code == 400
    assert "Нужны явные ответы о питании и инструментах" in response.text
    assert 'id="err-restrictions_answer"' in response.text
    assert 'name="dislikes" value="2" checked' in response.text


def test_setup_tools_without_meals_keeps_selection_on_error(client: TestClient) -> None:
    """P0-04: `FieldError` (техника не покрывает приёмы) перерисовывает форму с вводом."""
    seed_catalog(client)
    response = post(client, "/setup", _setup_payload(client, available_tool_ids=["stove"]))
    assert response.status_code == 400
    body = response.text
    assert "кухонной техники не хватает" in body
    assert 'id="err-tools"' in body
    assert 'name="available_tool_ids" value="stove" checked' in body
    assert 'name="available_tool_ids" value="pot" checked' not in body
    assert 'name="excluded_ingredient_ids" value="1" checked' in body
    with session_scope(factory(client)) as session:
        assert ProfileService(session).get_profile() is None


def test_setup_valid_form_saves_and_redirects(client: TestClient) -> None:
    seed_catalog(client)
    payload = _setup_payload(client)
    response = post(client, "/setup", payload)
    assert response.status_code == 303, response.text
    with session_scope(factory(client)) as session:
        profile = ProfileService(session).get_profile()
        assert profile is not None
        assert [(m.id, m.label, m.kcal_target) for m in profile.members] == [
            ("anna", "Анна", Decimal("1800")), ("boris", "Борис", Decimal("2400")),
        ]
        assert profile.excluded_ingredient_ids == [1]
        assert profile.dislikes == [2]
        assert profile.allergen_exclusions == ["молоко"]
        assert profile.location_query is not None
        assert profile.location_query.coordinates is not None
        assert profile.location_query.coordinates.latitude == Decimal("55.75")
    # Повторный POST со старой версией — 409, как раньше.
    assert post(client, "/setup", payload).status_code == 409
