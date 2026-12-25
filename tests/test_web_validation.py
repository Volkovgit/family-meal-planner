"""P0-04: валидация `/start` и `/setup` — лимиты, ошибки у поля, сохранение ввода.

Проверяем: 400 с перерисовкой формы (а не общая `error.html`), сообщение у
поля (`role="alert"`, `aria-invalid`, `aria-describedby`), сохранение введённых
значений (участники, продукты, инструменты), XSS-экранирование и отсутствие
созданного плана/черновика при ошибке.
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
from sqlalchemy import func, select
from sqlalchemy.orm import Session, sessionmaker

from app import main
from app.config import DEFAULTS, Settings
from app.db.models import PlanRow
from app.db.session import session_scope
from app.services.contracts import Tool
from app.services.profile.service import ProfileService
from app.services.recipes.service import CatalogService
from app.web.routes import pages
from tests.factories import make_ingredient, make_recipe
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


def _form_field_block(body: str, field_name: str) -> str:
    """Вернуть HTML-блок `.form-field`, в котором находится поле `field_name`."""
    blocks = re.findall(r'<div class="form-field">.*?</div>', body, re.S)
    matches = [block for block in blocks if f'name="{field_name}"' in block]
    assert len(matches) == 1, f"ожидался один .form-field для {field_name}, найдено {len(matches)}"
    return matches[0]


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


@pytest.mark.parametrize(("field_name", "field_value", "error_id"), [
    ("max_total_min", "abc", "err-max_total_min"),
    ("difficulty", "expert", "err-difficulty"),
    ("cook_servings", "100", "err-cook_servings"),
])
def test_start_extended_grid_errors_live_inside_their_form_field(
    client: TestClient, field_name: str, field_value: str, error_id: str,
) -> None:
    """Ошибка поля в `.form-grid` — в том же `.form-field`, что и само поле."""
    seed_catalog(client)
    response = post(client, "/start", {
        "mode": "advanced", **_two_members(), "duration_days": "7", field_name: field_value,
    })
    assert response.status_code == 400
    block = _form_field_block(response.text, field_name)
    assert f'id="{error_id}"' in block and 'role="alert"' in block
    assert block.index(f'name="{field_name}"') < block.index(f'id="{error_id}"')


@pytest.mark.parametrize(("extra", "field_name", "error_id"), [
    (
        {"add_snacks": "1", "snacks_per_day": "9", "snack_max_kcal": "150"},
        "snacks_per_day", "err-snacks_per_day",
    ),
    (
        {"add_snacks": "1", "snacks_per_day": "1", "snack_max_kcal": "50000"},
        "snack_max_kcal", "err-snack_max_kcal",
    ),
])
def test_start_snack_grid_errors_live_inside_their_form_field(
    client: TestClient, extra: dict[str, str], field_name: str, error_id: str,
) -> None:
    """Ошибка в сетке перекусов не уезжает к соседнему полю."""
    seed_catalog(client)
    response = post(client, "/start", {
        "mode": "advanced", **_two_members(), "duration_days": "7", **extra,
    })
    assert response.status_code == 400
    block = _form_field_block(response.text, field_name)
    assert f'id="{error_id}"' in block and 'role="alert"' in block
    assert block.index(f'name="{field_name}"') < block.index(f'id="{error_id}"')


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


def test_setup_error_summary_has_correct_grammar(client: TestClient) -> None:
    """P29/T2: сводка ошибок `/setup` — как на `/start`, без «отмечено 1 ошибка»."""
    seed_catalog(client)
    response = post(client, "/setup", _setup_payload(client, member_label=["", "Борис"]))
    assert response.status_code == 400
    body = response.text
    assert "Найдено: 1 ошибка" in body
    assert "Проверьте поля формы:" in body
    assert "отмечено 1 ошибка" not in body
    assert "Проверьте введённые данные" not in body


def test_setup_empty_existing_member_does_not_silently_delete(client: TestClient) -> None:
    """Очищенные имя/ккал участника с сохранённым id — 400, профиль в БД не меняется."""
    seed_catalog(client)
    assert post(client, "/setup", _setup_payload(client)).status_code == 303
    with session_scope(factory(client)) as session:
        version = ProfileService(session).get_profile_version()
    assert version is not None
    response = post(client, "/setup", _setup_payload(
        client,
        version=str(version),
        member_id=["anna", "boris"],
        member_label=["", "Борис"],
        member_kcal=["", "2400"],
    ))
    assert response.status_code == 400
    body = response.text
    assert "Укажите имя" in body
    assert 'id="err-member_label-0"' in body
    assert 'name="member_id" value="anna"' in body
    assert 'name="member_id" value="boris"' in body
    with session_scope(factory(client)) as session:
        profile = ProfileService(session).get_profile()
        assert profile is not None
        assert [(member.id, member.label) for member in profile.members] == [
            ("anna", "Анна"), ("boris", "Борис"),
        ]


def test_setup_error_preserves_radio_answers_and_retry_succeeds(client: TestClient) -> None:
    """После 400 из-за другого поля выбранные radio и техника сохраняются, повтор проходит."""
    seed_catalog(client)
    invalid = post(client, "/setup", _setup_payload(client, no_repeat_days="99"))
    assert invalid.status_code == 400
    body = invalid.text
    assert "Нужны явные ответы" not in body
    assert re.search(r'name="restrictions_answer" value="specified"[^>]*checked', body)
    assert not re.search(r'name="restrictions_answer" value="none"[^>]*checked', body)
    assert re.search(r'name="tools_answer" value="specified"[^>]*checked', body)
    assert not re.search(r'name="tools_answer" value="none"[^>]*checked', body)
    assert 'name="available_tool_ids" value="stove" checked' in body
    assert 'name="available_tool_ids" value="pot" checked' in body

    none = post(client, "/setup", {
        "version": "0",
        "member_id": ["anna"], "member_label": ["Анна"], "member_kcal": ["1800"],
        "restrictions_answer": "none", "tools_answer": "none", "no_repeat_days": "99",
    })
    assert none.status_code == 400
    assert re.search(r'name="restrictions_answer" value="none"[^>]*checked', none.text)
    assert re.search(r'name="tools_answer" value="none"[^>]*checked', none.text)

    fixed = post(client, "/setup", _setup_payload(client, no_repeat_days="4"))
    assert fixed.status_code == 303, fixed.text
    with session_scope(factory(client)) as session:
        profile = ProfileService(session).get_profile()
        assert profile is not None
        assert profile.restrictions_answered is True
        assert profile.tools_answered is True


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
    assert 'id="kitchen-tools" aria-invalid="true" aria-describedby="err-tools"' in body
    assert (
        'aria-label="Доступная кухонная техника" aria-invalid="true" aria-describedby="err-tools"'
        in body
    )
    assert 'name="available_tool_ids" value="stove" checked' in body
    assert 'name="available_tool_ids" value="pot" checked' not in body
    assert 'name="excluded_ingredient_ids" value="1" checked' in body
    with session_scope(factory(client)) as session:
        assert ProfileService(session).get_profile() is None


@pytest.mark.parametrize(("updates", "field_name", "error_id"), [
    ({"allergen_exclusions": "молоко, " * 20}, "allergen_exclusions", "err-allergen_exclusions"),
    ({"diet": "в" * 51}, "diet", "err-diet"),
    ({"latitude": "999"}, "latitude", "err-latitude"),
    ({"longitude": "999"}, "longitude", "err-longitude"),
])
def test_setup_grid_errors_live_inside_their_form_field(
    client: TestClient, updates: Fields, field_name: str, error_id: str,
) -> None:
    """Ошибки полей `.form-grid` на `/setup` остаются под своим полем."""
    seed_catalog(client)
    response = post(client, "/setup", _setup_payload(client, **updates))
    assert response.status_code == 400
    block = _form_field_block(response.text, field_name)
    assert f'id="{error_id}"' in block and 'role="alert"' in block
    assert block.index(f'name="{field_name}"') < block.index(f'id="{error_id}"')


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


def test_setup_tools_none_ignores_stale_checked_tools(client: TestClient) -> None:
    """P15: без JS остаются отмеченные инструменты — сохраняем профиль без них."""
    with session_scope(factory(client)) as session:
        catalog = CatalogService(session)
        for tool_id in ("stove", "pot"):
            catalog.add_tool(Tool(id=tool_id, name=tool_id, kind="appliance"))
        catalog.add_ingredient(make_ingredient(id=1, name="Продукт 1", composition_reviewed=True))
        for recipe_id, meal in enumerate(("zavtrak", "obed", "uzhin"), start=1):
            catalog.add_recipe(make_recipe(
                id=recipe_id, title=f"{meal}-{recipe_id}", meal=meal, tools=(),
            ))
    response = post(client, "/setup", _setup_payload(
        client,
        restrictions_answer="none",
        excluded_ingredient_ids=[],
        dislikes=[],
        allergen_exclusions="",
        diet="",
        tools_answer="none",
        available_tool_ids=["stove", "pot"],
    ))
    assert response.status_code == 303, response.text
    with session_scope(factory(client)) as session:
        profile = ProfileService(session).get_profile()
        assert profile is not None
        assert profile.tools_answered is True
        assert profile.available_tool_ids == []


def test_setup_restrictions_none_ignores_stale_restrictions(client: TestClient) -> None:
    """P15: без JS остаются отмеченные ограничения — сохраняем профиль без них."""
    seed_catalog(client)
    response = post(client, "/setup", _setup_payload(
        client,
        restrictions_answer="none",
        excluded_ingredient_ids=["1"],
        dislikes=["2"],
        allergen_exclusions="молоко",
        diet="vegetarian",
    ))
    assert response.status_code == 303, response.text
    with session_scope(factory(client)) as session:
        profile = ProfileService(session).get_profile()
        assert profile is not None
        assert profile.restrictions_answered is True
        assert profile.excluded_ingredient_ids == []
        assert profile.dislikes == []
        assert profile.allergen_exclusions == []
        assert profile.diet is None


@pytest.mark.parametrize(("updates", "message"), [
    ({"excluded_ingredient_ids": ["999999"]}, "Неизвестный ингредиент"),
    ({"allergen_exclusions": "молоко, " * 20}, "не длиннее 100 символов"),
])
def test_setup_restrictions_none_still_validates_explicit_values(
    client: TestClient, updates: Fields, message: str,
) -> None:
    seed_catalog(client)
    response = post(client, "/setup", _setup_payload(
        client, restrictions_answer="none", **updates,
    ))
    assert response.status_code == 400
    assert message in response.text
