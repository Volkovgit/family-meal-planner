"""P1-08: ценовой модуль необязателен, но о стоимости понятно и её видно.

Проверяем:
- в основном потоке (меню без цен) на `/plan` и `/shopping` нет технического жаргона
  «без подбора товаров и стоимости» — вместо него понятная фраза «Цены не подключены»
  и ссылка «Как посчитать стоимость» на `/prices`;
- в простом потоке `_pricing_enabled=False`: цены не требуются, меню принимается без них;
- при архивной котировке (`basket_quote`) итог показывается в `/plan` и `/shopping`,
  а пояснение «цены не подключены» не выводится;
- ссылка ведёт на `/prices` с выбранной неделей, когда неделя известна;
- основной поток не переписывает снимок меню при просмотре.
"""
from __future__ import annotations

from typing import cast

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from sqlalchemy.orm import Session, sessionmaker

from app.db.session import session_scope
from app.services.contracts import MenuPlan
from app.services.prices.planning import CostService
from app.services.profile.service import ProfileService
from tests.test_web import client as _shared_client  # noqa: F401
from tests.test_web import (
    factory,
    fields,
    post,
    preview_id,
    seed_synthetic,
)

# Технический жаргон из бэклога: на страницах его быть не должно.
JARGON = "без подбора товаров и стоимости"
COST_NOTE = "Цены не подключены"
COST_LINK = "Как посчитать стоимость"
SHOPPING_OLD = "Количество без подбора товаров и стоимости"


@pytest.fixture()
def client(_shared_client: TestClient) -> TestClient:  # noqa: F811
    return _shared_client


def _factory(client: TestClient) -> sessionmaker[Session]:
    return cast(sessionmaker[Session], cast(FastAPI, client.app).state.session_factory)


def _accepted_unpriced_plan(client: TestClient) -> tuple[int, str]:
    """Обычный поток без цен: анкета без бюджета/магазина, меню принято."""
    week, _ = seed_synthetic(client)
    with session_scope(factory(client)) as session:
        profiles = ProfileService(session)
        profile = profiles.get_profile()
        assert profile is not None
        request, version = profiles.get_week_request(week)
        unpriced = request.model_copy(update={"budget_kopecks": None, "store_id": None})
        profiles.save_week_request(unpriced, expected_version=version)
        current_version = version + 1
    draft_id = preview_id(post(client, "/generate", {"week": week, "version": str(current_version)}))
    accepted_id = preview_id(post(
        client, "/accept", fields(client, f"/preview?id={draft_id}", "/accept"),
    ))
    return accepted_id, week


def _priced_plan(client: TestClient) -> tuple[int, int]:
    """Архивная котировка (ценовой путь `CostService`), отдельно от основного потока."""
    week, _ = seed_synthetic(client)
    with session_scope(factory(client)) as session:
        profiles = ProfileService(session)
        profile = profiles.get_profile()
        assert profile is not None and profile.store_id is not None
        request, version = profiles.get_week_request(week)
        priced = request.model_copy(update={"budget_kopecks": 700001, "store_id": profile.store_id})
        profiles.save_week_request(priced, expected_version=version)
        cost = CostService(session)
        result = cost.generate_for_week(week)
        assert result.status == "ready", result.reasons
        plan_id = cost.save_plan(result)
        document = cost.get_document(plan_id)
        assert isinstance(document, MenuPlan) and document.basket_quote is not None
    return plan_id, week


def test_unpriced_plan_and_shopping_show_plain_cost_hint(client: TestClient) -> None:
    plan_id, week = _accepted_unpriced_plan(client)
    plan_page = client.get(f"/plan?id={plan_id}")
    assert plan_page.status_code == 200
    shopping_page = client.get(f"/shopping?id={plan_id}")
    assert shopping_page.status_code == 200
    for page in (plan_page.text, shopping_page.text):
        assert JARGON not in page.casefold()
        assert SHOPPING_OLD not in page
        assert COST_NOTE in page
        assert COST_LINK in page
        # Ссылка на страницу настройки цен; неделя передаётся, если известна.
        assert f'href="/prices?week={week}"' in page
        assert "purchase" not in page  # никаких технических ключей в разметке
        # Количества остаются на месте: цены не подменяют список.
        assert "Количество продуктов рассчитано по меню" in page


def test_unpriced_plan_outside_admin_mode_has_no_store_or_prices_links(client: TestClient) -> None:
    plan_id, _ = _accepted_unpriced_plan(client)
    for path in (f"/plan?id={plan_id}", f"/shopping?id={plan_id}", "/start"):
        page = client.get(path)
        assert page.status_code == 200
        assert 'href="/stores"' not in page.text
        assert "Магазин:" not in page.text
        assert "Итого" not in page.text


def test_priced_plan_shows_total_and_hides_cost_hint(client: TestClient) -> None:
    plan_id, _ = _priced_plan(client)
    plan_page = client.get(f"/plan?id={plan_id}")
    assert plan_page.status_code == 200
    assert "399.96" in plan_page.text
    assert COST_NOTE not in plan_page.text
    shopping_page = client.get(f"/shopping?id={plan_id}")
    assert shopping_page.status_code == 200
    assert "Итого 399.96" in shopping_page.text
    assert COST_NOTE not in shopping_page.text


def test_priced_plan_view_does_not_rewrite_snapshot(client: TestClient) -> None:
    from app.db.models import PlanRow

    plan_id, _ = _priced_plan(client)
    with session_scope(factory(client)) as session:
        original = session.get(PlanRow, plan_id).snapshot_json
    assert client.get(f"/plan?id={plan_id}").status_code == 200
    assert client.get(f"/shopping?id={plan_id}").status_code == 200
    with session_scope(factory(client)) as session:
        assert session.get(PlanRow, plan_id).snapshot_json == original


def test_price_hint_is_registered_as_template_partial() -> None:
    from app.web.routes import pages

    assert pages.templates.env.get_template("quote_note.html") is not None
