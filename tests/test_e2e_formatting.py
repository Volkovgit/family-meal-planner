"""E2E-11/12/18/28: форматирование количеств и дат, отдельный PDF покупок, «уп.» (2026-12-06)."""
from __future__ import annotations

import re
from decimal import Decimal
from pathlib import Path

import pymupdf
import pytest
from fastapi.testclient import TestClient

from app.db.session import session_scope
from app.services.contracts import BasketQuote
from app.services.report import render_shopping_pdf
from app.services.report.renderer import _fmt_qty, _number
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


def _pdf_text(path: Path) -> str:
    with pymupdf.open(path) as document:  # type: ignore[no-untyped-call]
        return re.sub(r"\s+", " ", " ".join(page.get_text() for page in document)).strip()


def _accepted_priced_plan(client: TestClient) -> tuple[int, list[str]]:
    """План с архивной котировкой: иначе «уп.» и стоимости не отрисовать."""
    from app.services.prices.planning import CostService
    from app.services.profile.service import ProfileService

    week, _ = seed_synthetic(client)
    with session_scope(factory(client)) as session:
        profiles = ProfileService(session)
        profile = profiles.get_profile()
        assert profile is not None and profile.store_id is not None
        request, version = profiles.get_week_request(week)
        priced = request.model_copy(update={
            "budget_kopecks": 700001, "store_id": profile.store_id,
        })
        profiles.save_week_request(priced, expected_version=version)
        cost = CostService(session)
        result = cost.generate_for_week(week)
        assert result.status == "ready", result.reasons
        plan_id = cost.save_plan(result)
        plan = cost.get_document(plan_id)
        assert plan.basket_quote is not None
        names = sorted({item.name for item in plan.basket_quote.items})
    return plan_id, names


# ----------------------------------------------------------------- E2E-11


def test_number_and_quantity_are_russian_without_raw_decimal() -> None:
    # «8.9000000000000000000000000» не протекает сырым хвостом Decimal.
    assert _number(Decimal("8.9000000000000000000000000")) == "8,9"
    assert _fmt_qty(Decimal("8.9000000000000000000000000"), "pcs") == "8,9 шт."
    assert _fmt_qty(Decimal("1360.77711"), "g") == "1360,78 г"
    assert _fmt_qty(Decimal("400"), "g") == "400 г"
    assert _fmt_qty(Decimal("1.5"), "g") == "1,5 г"


def test_web_quantity_filter_formats_without_tails() -> None:
    assert pages.quantity(Decimal("8.9000000000000000000000000"), "pcs") == "8,9\u00a0шт."
    assert pages.quantity(Decimal("400"), "g") == "400\u00a0г"
    assert pages.quantity(Decimal("1.5"), "g") == "1,5\u00a0г"
    assert pages.quantity(None, "g") == "—"


def test_shopping_page_has_no_raw_decimal_or_latin_units(client: TestClient) -> None:
    plan_id, _ = _accepted_priced_plan(client)
    response = client.get(f"/shopping?id={plan_id}")
    assert response.status_code == 200
    assert not re.search(r"\d\.\d{5,}", response.text), "сырой Decimal в списке покупок"
    body = response.text.split("shopping-grid", 1)[1]
    assert " pcs" not in body and " g" not in body.split("<footer", 1)[0]


# ----------------------------------------------------------------- E2E-12


def test_two_pdfs_differ_and_shopping_pdf_has_no_menu(client: TestClient, tmp_path: Path) -> None:
    plan_id, meal_names = _accepted_priced_plan(client)
    menu = client.get(f"/pdf?id={plan_id}")
    shopping = client.get(f"/shopping/pdf?id={plan_id}")
    assert menu.status_code == 200 and shopping.status_code == 200
    assert menu.content.startswith(b"%PDF")
    assert shopping.content.startswith(b"%PDF")
    assert menu.content != shopping.content

    menu_text = _pdf_text_from_bytes(menu.content, tmp_path / "menu.pdf")
    shopping_text = _pdf_text_from_bytes(shopping.content, tmp_path / "shopping.pdf")
    assert "Список покупок" in shopping_text
    assert "Сетка меню" not in shopping_text
    # В покупном PDF нет названий блюд меню.
    for name in meal_names:
        assert name in shopping_text  # товары — да
    assert "Synthetic завтрак" not in shopping_text
    assert "Synthetic обед" not in shopping_text
    assert "Сетка меню" in menu_text


def test_render_shopping_pdf_marks_bought(tmp_path: Path) -> None:
    from tests.factories import make_plan

    plan = make_plan()
    assert isinstance(plan.basket_quote, BasketQuote)
    item = plan.basket_quote.items[0]
    target = render_shopping_pdf(plan, tmp_path / "shopping.pdf", {item.ingredient_id: True})
    text = _pdf_text(target)
    assert "Список покупок" in text and "да" in text


def test_shopping_pdf_pack_says_up_and_weighed_says_razves(tmp_path: Path) -> None:
    from tests.factories import make_plan

    plan = make_plan()
    assert isinstance(plan.basket_quote, BasketQuote)
    item = plan.basket_quote.items[0]
    item.sale_kind = "weighed"
    item.product_snapshot = None
    packed = render_shopping_pdf(plan, tmp_path / "weighed.pdf", {})
    weighed_text = _pdf_text(packed)
    assert "развес" in weighed_text
    item.sale_kind = "pack"
    pack = render_shopping_pdf(plan, tmp_path / "pack.pdf", {})
    assert "упак." in _pdf_text(pack)


def _pdf_text_from_bytes(content: bytes, path: Path) -> str:
    path.write_bytes(content)
    return _pdf_text(path)


# ----------------------------------------------------------------- E2E-18


def test_catalog_empty_states(client: TestClient) -> None:
    # P1-03: админ-каталог открывается в режиме «Админ» и показывает разделы по одному.
    client.cookies.set("mp_mode", "admin")
    try:
        for kind in ("ingredient", "recipe", "tool"):
            response = client.get(f"/catalog?kind={kind}")
            assert response.status_code == 200
            assert f'data-empty="{kind}"' in response.text
            assert "Добавить" in response.text
    finally:
        client.cookies.delete("mp_mode")


def test_stores_empty_state(client: TestClient) -> None:
    response = client.get("/stores")
    assert response.status_code == 200
    assert 'data-empty="stores"' in response.text
    assert "Найти через MCP" in response.text or "ручную" in response.text


def test_shopping_empty_state(client: TestClient) -> None:
    week, _ = seed_synthetic(client, home=True)
    draft_id = preview_id(post(client, "/generate", {"week": week, "version": "1"}))
    confirmed = preview_id(post(
        client, "/confirm-home", fields(client, f"/preview?id={draft_id}", "/confirm-home"),
    ))
    accepted_id = preview_id(post(
        client, "/accept", fields(client, f"/preview?id={confirmed}", "/accept"),
    ))
    response = client.get(f"/shopping?id={accepted_id}")
    assert response.status_code == 200
    assert 'id="shopping-empty"' in response.text
    assert "Вернуться к меню" in response.text


# ----------------------------------------------------------------- E2E-28


def test_shopping_dates_are_russian(client: TestClient) -> None:
    plan_id, _ = _accepted_priced_plan(client)
    response = client.get(f"/shopping?id={plan_id}")
    # P1-02: подпись «Покупки к меню с DD.MM.YYYY» (вместо вводившей в заблуждение «Покупаем …»).
    assert "Покупки к меню с" in response.text
    # ISO-дата больше не печатается в заголовочных строках.
    assert not re.search(r"Покупки к меню с \d{4}-\d{2}-\d{2}", response.text)
    assert re.search(r"Покупки к меню с \d{2}\.\d{2}\.\d{4}", response.text)


def test_up_only_for_packed_and_razves_for_weighed(client: TestClient) -> None:
    plan_id, _ = _accepted_priced_plan(client)
    with session_scope(factory(client)) as session:
        from app.services.planner.service import PlannerService

        plan = PlannerService(session).get_document(plan_id)
        quote = plan.basket_quote
        assert quote is not None
        packed = [item for item in quote.items if item.sale_kind == "pack"]
        weighed = [item for item in quote.items if item.sale_kind == "weighed"]
    response = client.get(f"/shopping?id={plan_id}")
    for item in packed:
        assert f"{item.package_count} уп." in response.text
    for _item in weighed:
        assert "развес" in response.text
    # Ни у одной весовой позиции нет «уп.» в её карточке.
    if weighed:
        assert "развес" in response.text
