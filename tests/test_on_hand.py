"""Кладовая («что уже есть дома») на `/shopping` (P2-04): форма, сохранение, пересчёт."""
from __future__ import annotations

import re
from decimal import Decimal

import pytest
from fastapi.testclient import TestClient

from app.db.models import PlanRow
from app.db.session import session_scope
from app.services.contracts import MenuPlan, OnHandItem
from app.services.planner.service import PlannerService
from app.services.profile.service import ProfileService
from app.text import shop_quantity
from tests.test_web import client as _shared_client  # noqa: F401
from tests.test_web import factory, fields, post, preview_id, seed_synthetic


@pytest.fixture()
def client(_shared_client: TestClient) -> TestClient:  # noqa: F811
    return _shared_client


def _accepted_plan(client: TestClient) -> tuple[int, int, Decimal]:
    """Принять меню без цен и вернуть (plan_id, ingredient_id, нужное количество)."""
    week, ingredient_id = seed_synthetic(client)
    draft_id = preview_id(post(client, "/generate", {"week": week, "version": "1"}))
    accepted_id = preview_id(post(
        client, "/accept", fields(client, f"/preview?id={draft_id}", "/accept"),
    ))
    with session_scope(factory(client)) as session:
        plan = PlannerService(session).get_document(accepted_id)
        assert isinstance(plan, MenuPlan) and plan.shopping_list is not None
        needed = next(
            item.quantity for item in plan.shopping_list.items if item.ingredient_id == ingredient_id
        )
    return accepted_id, ingredient_id, needed


def _home_section(html: str) -> str:
    return html.split('id="home-items"', 1)[1].split("</section>", 1)[0]


def test_shopping_page_has_on_hand_form_working_without_js(client: TestClient) -> None:
    plan_id, ingredient_id, needed = _accepted_plan(client)
    page = client.get(f"/shopping?id={plan_id}")
    assert page.status_code == 200
    body = page.text
    assert "Что уже есть дома" in body
    assert 'action="/shopping/on-hand"' in body
    assert 'method="post"' in body
    form = body.split('id="on-hand"', 1)[1].split("</section>", 1)[0]
    assert f'name="plan_id" value="{plan_id}"' in form
    assert 'name="version" value="1"' in form
    assert 'name="csrf_token"' in form
    assert f'name="on_hand" value="{ingredient_id}"' in form
    assert f'for="on-hand-{ingredient_id}"' in form
    assert f'name="qty_{ingredient_id}"' in form
    assert "достаточно для меню" in form
    assert "Сохранить, что есть дома" in form
    # Подсказка о нужном количестве в форме совпадает с потребностью меню.
    assert shop_quantity(needed, "g") in form


def test_save_on_hand_rebuilds_shopping_and_keeps_plan_snapshot(client: TestClient) -> None:
    plan_id, ingredient_id, needed = _accepted_plan(client)
    with session_scope(factory(client)) as session:
        original_json = session.get(PlanRow, plan_id).snapshot_json
    response = post(client, "/shopping/on-hand", {
        "plan_id": str(plan_id), "version": "1", "on_hand": [str(ingredient_id)],
    })
    assert response.status_code == 303
    assert response.headers["location"] == f"/shopping?id={plan_id}"
    with session_scope(factory(client)) as session:
        request, version = ProfileService(session).get_week_request("2026-W50")
        assert version == 2
        assert request.on_hand == [OnHandItem(
            ingredient_id=ingredient_id, enough=True, confirmed_for_qty=needed, unit="g",
        )]
        # Снимок принятого меню (и его история) не переписывается.
        assert session.get(PlanRow, plan_id).snapshot_json == original_json
    page = client.get(f"/shopping?id={plan_id}")
    assert page.status_code == 200
    assert 'id="shopping-empty"' in page.text
    assert 'class="shopping-grid"' not in page.text
    assert "Покупать пока нечего" in page.text
    home = _home_section(page.text)
    assert "Synthetic крупа" in home
    assert shop_quantity(needed, "g") in home
    assert "подтверждено" in home
    # Статус подтверждения видит обычный пользователь; админ-классов в разметке нет.
    assert 'class="admin-only"' not in home


def test_on_hand_quantity_is_confirmed_and_outdated_status_is_shown(client: TestClient) -> None:
    plan_id, ingredient_id, needed = _accepted_plan(client)
    enough_qty = needed + Decimal("100")
    saved = post(client, "/shopping/on-hand", {
        "plan_id": str(plan_id), "version": "1", "on_hand": [str(ingredient_id)],
        f"qty_{ingredient_id}": f"{enough_qty:f}",
    })
    assert saved.status_code == 303
    with session_scope(factory(client)) as session:
        request, version = ProfileService(session).get_week_request("2026-W50")
    assert version == 2
    assert request.on_hand[0].confirmed_for_qty == enough_qty
    home = _home_section(client.get(f"/shopping?id={plan_id}").text)
    assert "подтверждено" in home
    # Меньше потребности — статус «устарело» виден пользователю, отметка сохраняется.
    outdated = post(client, "/shopping/on-hand", {
        "plan_id": str(plan_id), "version": "2", "on_hand": [str(ingredient_id)],
        f"qty_{ingredient_id}": "1",
    })
    assert outdated.status_code == 303
    with session_scope(factory(client)) as session:
        request, _ = ProfileService(session).get_week_request("2026-W50")
    assert request.on_hand[0].confirmed_for_qty == Decimal("1")
    home = _home_section(client.get(f"/shopping?id={plan_id}").text)
    assert "устарело, нужно сверить" in home


def test_uncheck_returns_product_to_shopping_list_and_preserves_origin(client: TestClient) -> None:
    plan_id, ingredient_id, _ = _accepted_plan(client)
    assert post(client, "/shopping/on-hand", {
        "plan_id": str(plan_id), "version": "1", "on_hand": [str(ingredient_id)],
        "from": "menu",
    }).headers["location"] == f"/shopping?id={plan_id}&from=menu"
    data = fields(client, f"/shopping?id={plan_id}&from=menu", "/shopping/on-hand")
    assert data["version"] == "2"
    data.pop("on_hand", None)
    data.pop(f"qty_{ingredient_id}", None)
    unmarked = post(client, "/shopping/on-hand", data)
    assert unmarked.status_code == 303
    assert unmarked.headers["location"] == f"/shopping?id={plan_id}&from=menu"
    with session_scope(factory(client)) as session:
        request, version = ProfileService(session).get_week_request("2026-W50")
    assert version == 3 and request.on_hand == []
    page = client.get(f"/shopping?id={plan_id}").text
    assert 'class="shopping-grid"' in page
    assert f'name="ingredient_id" value="{ingredient_id}"' in page
    assert 'id="home-items"' not in page


def test_on_hand_rejects_bad_csrf_version_and_input(client: TestClient) -> None:
    plan_id, ingredient_id, _ = _accepted_plan(client)
    page = client.get(f"/shopping?id={plan_id}")  # получаем CSRF-cookie
    assert page.status_code == 200
    denied = client.post(
        "/shopping/on-hand",
        content=f"plan_id={plan_id}&version=1&on_hand={ingredient_id}",
        headers={"Content-Type": "application/x-www-form-urlencoded"},
    )
    assert denied.status_code == 403
    stale = post(client, "/shopping/on-hand", {
        "plan_id": str(plan_id), "version": "99", "on_hand": [str(ingredient_id)],
    })
    assert stale.status_code == 409
    unknown = post(client, "/shopping/on-hand", {
        "plan_id": str(plan_id), "version": "1", "on_hand": ["999999"],
    })
    assert unknown.status_code == 400
    bad_qty = post(client, "/shopping/on-hand", {
        "plan_id": str(plan_id), "version": "1", "on_hand": [str(ingredient_id)],
        f"qty_{ingredient_id}": "abc",
    })
    assert bad_qty.status_code == 400
    negative_qty = post(client, "/shopping/on-hand", {
        "plan_id": str(plan_id), "version": "1", "on_hand": [str(ingredient_id)],
        f"qty_{ingredient_id}": "-5",
    })
    assert negative_qty.status_code == 400
    with session_scope(factory(client)) as session:
        request, version = ProfileService(session).get_week_request("2026-W50")
    assert version == 1 and request.on_hand == []
    assert not re.search(r"Traceback", bad_qty.text)


def test_new_week_request_does_not_inherit_on_hand(client: TestClient) -> None:
    plan_id, ingredient_id, _ = _accepted_plan(client)
    assert post(client, "/shopping/on-hand", {
        "plan_id": str(plan_id), "version": "1", "on_hand": [str(ingredient_id)],
    }).status_code == 303
    with session_scope(factory(client)) as session:
        service = ProfileService(session)
        fresh = service.new_week_request("2026-W51")
    assert fresh.on_hand == []
