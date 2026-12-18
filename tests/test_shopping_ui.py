"""Витрина списка покупок (P1-02): единицы, заголовки отделов, счётчик, bulk-отметки.

Отдельный файл: `tests/test_web.py` занят параллельными правками P0-03/P0-04.
"""
from __future__ import annotations

import re

import pytest
from fastapi.testclient import TestClient

from app.db.session import session_scope
from app.services.planner.service import PlannerService
from app.web.routes import pages
from tests.test_web import client as _shared_client  # noqa: F401
from tests.test_web import (
    factory,
    fields,
    post,
    preview_id,
    seed_synthetic,
)


@pytest.fixture()
def client(_shared_client: TestClient) -> TestClient:  # noqa: F811
    return _shared_client


def _accepted_plan(client: TestClient) -> tuple[int, int]:
    """Принять меню без цен (обычный поток) и вернуть (plan_id, ingredient_id)."""
    week, ingredient_id = seed_synthetic(client)
    draft_id = preview_id(post(client, "/generate", {"week": week, "version": "1"}))
    accepted_id = preview_id(post(
        client, "/accept", fields(client, f"/preview?id={draft_id}", "/accept"),
    ))
    return accepted_id, ingredient_id


def _checks(client: TestClient, plan_id: int) -> dict[int, bool]:
    with session_scope(factory(client)) as db:
        return PlannerService(db).shopping_checks(plan_id)


def _form_html(html: str, ingredient_id: int) -> str:
    marker = f'name="ingredient_id" value="{ingredient_id}"'
    start = html.find(marker)
    assert start != -1, "нет строки продукта в списке покупок"
    open_tag = html.rfind("<form", 0, start)
    return html[open_tag: html.find("</form>", start)]


def test_shopping_page_shows_counter_bulk_controls_and_no_fractional_pcs(
    client: TestClient,
) -> None:
    plan_id, ingredient_id = _accepted_plan(client)
    page = client.get(f"/shopping?id={plan_id}")
    assert page.status_code == 200
    # P1-02: счётчик «куплено K из N», итог по позициям и live-регион.
    assert 'role="status" aria-live="polite" data-shopping-status>Куплено 0 из ' in page.text
    assert "продукт" in page.text
    assert "Отметить всё" in page.text and "Сбросить отметки" in page.text
    assert 'name="ingredient_id" value="all"' in page.text
    assert 'name="ingredient_id" value="none"' in page.text
    # Дата: «Покупки к меню с …» (start_date), а не вчерашний shopping_date.
    assert "Покупки к меню с " in page.text
    assert "Покупаем" not in page.text
    # Штуки — целые, без «0,66 шт.» / дробных pcs.
    body = page.text.split("shopping-grid", 1)[1]
    assert not re.search(r"\d,\d+\s*шт\.", body)
    # Заголовок отдела человекочитаемый, а не сырой код каталога.
    assert "Крупы и бакалея" in page.text
    assert ">бакалея<" not in page.text
    # Доступность: у чекбокса есть связанный <label>, у кнопки — имя продукта.
    assert f'id="bought-{ingredient_id}"' in page.text
    assert f'<label for="bought-{ingredient_id}"' in page.text


def test_shopping_checkbox_has_markup_for_autosave_and_manual_fallback(
    client: TestClient,
) -> None:
    plan_id, ingredient_id = _accepted_plan(client)
    html = client.get(f"/shopping?id={plan_id}").text
    form = _form_html(html, ingredient_id)
    # Пометка для JS-автосохранения по change; без JS остаётся кнопка «Сохранить».
    assert "data-shopping-check" in form
    assert 'type="checkbox"' in form and 'name="previous"' in form
    assert 'aria-label="Сохранить отметку:' in form
    assert "Сохранить</button>" in form
    assert "forms.js" in html


def test_shopping_bulk_mark_all_and_reset(client: TestClient) -> None:
    plan_id, ingredient_id = _accepted_plan(client)
    marked = post(client, "/shopping/check", {
        "plan_id": str(plan_id), "ingredient_id": "all", "bought": "on",
    })
    assert marked.status_code == 303
    assert marked.headers["location"] == f"/shopping?id={plan_id}"
    assert _checks(client, plan_id) == {ingredient_id: True}
    page = client.get(f"/shopping?id={plan_id}")
    assert "Куплено 1 из 1" in page.text
    reset = post(client, "/shopping/check", {
        "plan_id": str(plan_id), "ingredient_id": "none",
    })
    assert reset.status_code == 303
    assert _checks(client, plan_id) == {ingredient_id: False}
    page = client.get(f"/shopping?id={plan_id}")
    assert "Куплено 0 из 1" in page.text


def test_shopping_bulk_keeps_origin_optimistic_check_and_csrf(client: TestClient) -> None:
    plan_id, ingredient_id = _accepted_plan(client)
    assert post(client, "/shopping/check", {
        "plan_id": str(plan_id), "ingredient_id": "all", "bought": "on", "from": "menu",
    }).headers["location"] == f"/shopping?id={plan_id}&from=menu"
    # Одиночная отметка не сломана bulk-ом и сохраняет optimistic check.
    single = post(client, "/shopping/check", {
        "plan_id": str(plan_id), "ingredient_id": str(ingredient_id),
        "previous": "1", "bought": "",
    })
    assert single.status_code == 303
    assert _checks(client, plan_id) == {ingredient_id: False}
    stale = post(client, "/shopping/check", {
        "plan_id": str(plan_id), "ingredient_id": str(ingredient_id),
        "previous": "1", "bought": "on",
    })
    assert stale.status_code == 409
    # Без CSRF — 403 (double-submit cookie).
    denied = client.post(
        "/shopping/check",
        content=f"plan_id={plan_id}&ingredient_id=all&bought=on",
        headers={"Content-Type": "application/x-www-form-urlencoded"},
    )
    assert denied.status_code == 403


def test_shopping_uses_shop_quantity_rounding(client: TestClient) -> None:
    """В витрине нет дробных «г»/«мл» и сырых хвостов Decimal (P1-02)."""
    plan_id, _ = _accepted_plan(client)
    page = client.get(f"/shopping?id={plan_id}").text
    body = page.split("shopping-grid", 1)[1]
    # Для граммов/мл после запятой не бывает сотых: округлено до градации.
    assert not re.search(r"\d,\d+\u00a0(г|мл)", body)
    assert not re.search(r"\d\.\d{5,}", page)
    assert "<p>Купить " in body


def test_shopping_autosave_js_is_served(client: TestClient) -> None:
    response = client.get("/static/forms.js")
    assert response.status_code == 200
    assert "submitShoppingCheck" in response.text
    assert "data-shopping-check" in response.text


def test_text_filters_are_registered_in_templates() -> None:
    assert pages.templates.env.globals["shop_quantity"] is not None
    assert pages.templates.env.globals["department_label"] is not None
    assert pages.templates.env.filters["shop_quantity"] is not None
