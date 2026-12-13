"""Независимые каталог, потребность и меню без обязательной котировки."""
from __future__ import annotations

import json
from decimal import Decimal
from itertools import count
from pathlib import Path

import pymupdf
import pytest
from pydantic import ValidationError
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.db.models import FamilyProfileRow, PlanRow, PriceObservationRow, StoreRow, WeekRequestRow
from app.services.contracts import (
    FamilyProfile,
    IngredientNeed,
    MenuDraft,
    MenuPlan,
    MenuRequest,
    OnHandItem,
    PurchasePolicy,
    RecipeIngredient,
    ShoppingList,
    Tool,
)
from app.services.planner.filtering import filter_recipes
from app.services.planner.search import generate
from app.services.planner.service import PlannerService
from app.services.planner.validate import validate_menu
from app.services.prices.planning import CostService
from app.services.profile.service import ProfileService
from app.services.recipes.service import CatalogService
from app.services.report import render_html, render_pdf, render_text
from app.services.shopping.requirements import build_shopping_list, shopping_list_for
from tests.factories import make_ingredient, make_observation, make_plan, make_store
from tests.test_planner import _fixed_cost_catalog, _fixed_request


@pytest.fixture(
    params=[(False, False), (True, False), (False, True), (True, True)],
    ids=["no-budget-no-store", "budget-only", "store-only", "budget-and-store"],
)
def unpriced_case(session: Session, monkeypatch: pytest.MonkeyPatch, request: pytest.FixtureRequest):
    """Старая анкета без/с положительным бюджетом и без/с настоящим магазином.

    Независимо от комбинации основной PlannerService не читает цены и
    не заменяет сохранённые ценовые данные; guard ниже падает при любой
    попытке build_snapshot/quote из основного сценария.
    """
    with_budget, with_store = request.param
    catalog = CatalogService(session)
    catalog.add_ingredient(make_ingredient())
    for tool_id in ("stove", "pot"):
        catalog.add_tool(Tool(id=tool_id, name=tool_id, kind="utensil"))
    for recipe in _fixed_cost_catalog():
        catalog.add_recipe(recipe)
    if with_store:
        from app.services.prices.service import PricesService

        prices = PricesService(session)
        prices.save_store(make_store())
        prices.add_observation(make_observation())
        prices.propose_mapping(1, 1, "100")
        prices.confirm_mapping(1, 1, "100")
    menu_request = _fixed_request(
        budget_kopecks=700000 if with_budget else None,
        store_id=1 if with_store else None,
    )
    ProfileService(session).save_profile(FamilyProfile.model_validate({
        key: value for key, value in menu_request.model_dump().items()
        if key in FamilyProfile.model_fields and key != "schema_version"
    }))
    ProfileService(session).save_week_request(menu_request)

    def no_prices(*args: object, **kwargs: object) -> None:
        pytest.fail("меню без стоимости не должно читать цены или вызывать quote")

    monkeypatch.setattr("app.services.planner.service.PricesService.build_snapshot", no_prices)
    monkeypatch.setattr("app.services.planner.service.quote", no_prices)
    monkeypatch.setattr("app.services.planner.search.quote", no_prices)
    return PlannerService(session), menu_request, with_budget, with_store


def test_catalog_lifecycle_without_family_menu_or_prices(session: Session) -> None:
    catalog = CatalogService(session)
    catalog.add_ingredient(make_ingredient())
    for tool_id in ("stove", "pot"):
        catalog.add_tool(Tool(id=tool_id, name=tool_id, kind="utensil"))
    recipe = catalog.add_recipe(_fixed_cost_catalog()[0])
    changed = catalog.update_recipe(recipe.model_copy(update={"title_ru": "Обновлённая карточка"}))
    approved = catalog.approve_recipe(changed.id)
    assert approved.title_ru == "Обновлённая карточка"
    assert approved.revision == 2
    assert catalog.list_recipes(status="approved") == [approved]
    for row in (FamilyProfileRow, WeekRequestRow, PlanRow, StoreRow, PriceObservationRow):
        assert session.scalar(select(func.count()).select_from(row)) == 0
    assert filter_recipes([approved], _fixed_request(budget_kopecks=None, store_id=None)).total() == 1
    assert catalog.hide_recipe(recipe.id).status == "hidden"


def test_unpriced_menu_persists_replaces_and_exports_without_price_data(
    session: Session, unpriced_case, tmp_path: Path,
) -> None:
    planner, request, with_budget, with_store = unpriced_case
    result = planner.generate_for_week(request.week_key)
    assert result.status == "ready", result.reasons
    assert result.plan is not None
    plan = result.plan
    assert plan.price_snapshot is None and plan.basket_quote is None
    # Бюджет и магазин проверяются независимо: наличие одного не подставляет другой.
    # Старая анкета не очищается и не дополняется новыми ценовыми значениями.
    assert plan.request_snapshot.budget_kopecks == request.budget_kopecks
    assert plan.request_snapshot.store_id == request.store_id
    if with_budget:
        assert plan.request_snapshot.budget_kopecks is not None
        assert plan.request_snapshot.budget_kopecks > 0
    else:
        assert plan.request_snapshot.budget_kopecks is None
    if with_store:
        assert plan.request_snapshot.store_id == 1
    else:
        assert plan.request_snapshot.store_id is None
    assert not plan.provenance.budget_search_attempted
    assert plan.provenance.budget_search_outcome == "not_attempted"
    assert validate_menu(plan, request).ok
    shopping = shopping_list_for(plan)
    assert [(item.name, item.quantity, item.unit) for item in shopping.items] == [
        ("Овсянка", Decimal(2625), "g"),
    ]
    preview_id = planner.save_draft(result)
    preview = PlannerService(session).get_result(preview_id)
    assert preview.status == "ready" and preview.plan is not None
    assert preview.plan.price_snapshot is None and preview.plan.basket_quote is None
    assert not preview.plan.provenance.budget_search_attempted
    accepted_id = planner.save_plan(preview)
    planner.set_shopping_check(accepted_id, 1, True)
    original_json = session.get(PlanRow, accepted_id).snapshot_json
    repeated = planner.generate_for_week(request.week_key)
    repeated_id = planner.save_plan(repeated)
    repeated_plan = planner.get_document(repeated_id)
    assert isinstance(repeated_plan, MenuPlan)
    assert repeated_plan.price_snapshot is None and repeated_plan.basket_quote is None
    assert not repeated_plan.provenance.budget_search_attempted
    assert [(item.name, item.quantity, item.unit) for item in shopping_list_for(repeated_plan).items] == [
        ("Овсянка", Decimal(2625), "g"),
    ]
    assert planner.shopping_checks(repeated_id) == {1: True}

    first = plan.entries[0]
    replacement = _fixed_cost_catalog()[0].model_copy(deep=True)
    replacement.source.source_id = "replacement-unpriced"
    replacement.title_ru = "Замена без цен"
    replacement.ingredients = [RecipeIngredient(ingredient_id=1, quantity=Decimal(400), unit="g")]
    replacement = CatalogService(session).add_recipe(replacement)
    changed = planner.replace_entry(
        repeated_id, first.day, first.meal, replacement.id,
        {portion.member_id: portion.servings for portion in first.portions or []},
    )
    assert changed.status == "ready" and changed.plan is not None, changed.reasons
    next_id = planner.save_plan(changed)
    restored = PlannerService(session).get_document(next_id)
    assert isinstance(restored, MenuPlan)
    assert restored.entries[0].recipe_id == replacement.id
    assert shopping_list_for(restored).items[0].quantity == Decimal(2750)
    assert planner.shopping_checks(next_id) == {1: False}
    assert session.get(PlanRow, accepted_id).snapshot_json == original_json
    assert restored.price_snapshot is None and restored.basket_quote is None
    if with_store:
        # Настоящие сохранённые магазин и цена остаются на месте без подмены.
        assert session.scalar(select(func.count()).select_from(StoreRow)) == 1
        assert session.scalar(select(func.count()).select_from(PriceObservationRow)) == 1
        observation = session.scalar(select(PriceObservationRow))
        assert observation is not None and observation.price_kopecks == 9999
    else:
        assert session.scalar(select(func.count()).select_from(StoreRow)) == 0
        assert session.scalar(select(func.count()).select_from(PriceObservationRow)) == 0
    for text in (render_text(restored), render_html(restored)):
        assert "Овсянка" in text and "2750 г" in text
        assert "Сумма покупки" not in text and "Исходный бюджет" not in text
        assert "0.00 ₽" not in text and "Магазин" not in text
    pdf = render_pdf(restored, tmp_path / "without-prices.pdf")
    with pymupdf.open(pdf) as document:  # type: ignore[no-untyped-call]
        text = " ".join(page.get_text() for page in document)
    assert "2750 г" in text and "Замена без цен" in text
    assert "Сумма покупки" not in text and "₽" not in text
    if not with_budget:
        with pytest.raises(ValueError, match="бюджет"):
            CostService(session).reprice(next_id)
    elif not with_store:
        with pytest.raises(ValueError, match="торговая точка"):
            CostService(session).reprice(next_id)
    # Полные предпосылки (бюджет и магазин) для явного пути проверяются
    # в tests/test_reprice.py и tests/test_cli.py на настоящих ценах.


@pytest.mark.parametrize(
    ("budget", "store_id", "reason"),
    [(None, None, "бюджет"), (700000, None, "торговая точка")],
)
def test_cost_generation_requires_real_budget_and_store(
    session: Session, budget: int | None, store_id: int | None, reason: str,
) -> None:
    """Явный ценовой вход не превращается молча в меню без цены."""
    catalog = CatalogService(session)
    catalog.add_ingredient(make_ingredient())
    for tool_id in ("stove", "pot"):
        catalog.add_tool(Tool(id=tool_id, name=tool_id, kind="utensil"))
    for recipe in _fixed_cost_catalog():
        catalog.add_recipe(recipe)
    request = _fixed_request(budget_kopecks=budget, store_id=store_id)
    ProfileService(session).save_profile(FamilyProfile.model_validate({
        key: value for key, value in request.model_dump().items()
        if key in FamilyProfile.model_fields and key != "schema_version"
    }))
    ProfileService(session).save_week_request(request)
    result = CostService(session).generate_for_week(request.week_key)
    assert result.status == "invalid_request"
    assert result.plan is None and result.draft is None
    assert any(reason in problem for problem in result.reasons)


@pytest.mark.parametrize("confirmed", [None, Decimal(2500)])
def test_unpriced_home_confirmation_and_increased_need(
    session: Session, unpriced_case, confirmed: Decimal | None,
) -> None:
    planner, request, *_ = unpriced_case
    request.on_hand = [OnHandItem(ingredient_id=1, enough=True, unit="g", confirmed_for_qty=confirmed)]
    ProfileService(session).save_week_request(request)
    result = planner.generate_for_week(request.week_key)
    assert result.status == "needs_home_confirmation" and result.draft is not None
    assert result.draft.quote is None
    assert shopping_list_for(result.draft).home_items[0].confirmation_status == (
        "pending" if confirmed is None else "outdated"
    )
    preview_id = planner.save_draft(result)
    original = session.get(PlanRow, preview_id).snapshot_json
    ready = planner.confirm_draft_home(preview_id)
    assert ready.status == "ready" and ready.plan is not None
    assert ready.plan.entries == result.draft.entries
    assert shopping_list_for(ready.plan).home_items[0].confirmed_for_qty == Decimal(2625)
    assert ready.plan.basket_quote is None
    accepted_id = planner.save_plan(ready)
    assert planner.shopping_checks(accepted_id) == {}
    assert session.get(PlanRow, preview_id).snapshot_json == original


def test_requirements_convert_and_partition_without_products() -> None:
    ingredients = {
        1: make_ingredient(density_g_per_ml=Decimal("0.8")),
        2: make_ingredient(id=2, name="Соль"),
        3: make_ingredient(
            id=3, name="Вода", unit="ml",
            purchase_policy=PurchasePolicy(kind="not_purchased", reason="Водопроводная вода"),
        ),
    }
    shopping = build_shopping_list([
        IngredientNeed(ingredient_id=1, quantity=Decimal(100), unit="g"),
        IngredientNeed(ingredient_id=1, quantity=Decimal(100), unit="ml"),
        IngredientNeed(ingredient_id=2, quantity=Decimal(20), unit="g"),
        IngredientNeed(ingredient_id=3, quantity=Decimal(500), unit="ml"),
    ], ingredients, [OnHandItem(ingredient_id=2, enough=True, unit="g", confirmed_for_qty=Decimal(25))])
    assert [(item.ingredient_id, item.quantity) for item in shopping.items] == [(1, Decimal(180))]
    assert shopping.home_items[0].needed_qty == Decimal(20)
    assert shopping.home_items[0].confirmation_status == "confirmed"
    assert shopping.not_purchased[0].needed_qty == Decimal(500)
    assert shopping.not_purchased[0].reason == "Водопроводная вода"
    assert shopping.unresolved == []
    assert not shopping.home_confirmation_pending


def test_unknown_conversion_preserves_raw_needs_not_guessed_amounts() -> None:
    needs = [
        IngredientNeed(ingredient_id=1, quantity=Decimal(2), unit="pcs"),
        IngredientNeed(ingredient_id=1, quantity=Decimal(50), unit="g"),
    ]
    shopping = build_shopping_list(needs, {1: make_ingredient()}, [])
    assert shopping.needs == needs
    assert shopping.unresolved == [1]
    assert shopping.items == []


def test_validation_names_missing_conversion_coefficients_not_quantities() -> None:
    """Причина должна называть продукт и требуемую единицу, а не количества. (synthetic)"""
    plan = make_plan()
    plan.shopping_list = ShoppingList(unresolved=[1])
    plan.recipe_snapshots[0].ingredients = {
        1: make_ingredient(1, name="Молоко", unit="ml"),
    }
    result = validate_menu(plan, plan.request_snapshot)
    issue = next(item for item in result.issues if item.code == "ingredient_data_missing")
    assert "Молоко" in issue.message
    assert "ml" in issue.message
    assert "коэффициент" in issue.message
    assert "количеств" not in issue.message
    assert "id=" not in issue.message


def test_unpriced_partial_draft_does_not_invent_quote(unpriced_case, monkeypatch: pytest.MonkeyPatch) -> None:
    _, request, *_ = unpriced_case
    ticks = count()
    with monkeypatch.context() as clock:
        clock.setattr("app.services.planner.search.time.monotonic", lambda: float(next(ticks)))
        result = generate(
            request=request, recipes=_fixed_cost_catalog(), ingredients={1: make_ingredient()}, deadline_s=0,
        )
    assert result.status == "timed_out" and result.draft is not None
    assert result.draft.quote is None and result.draft.price_snapshot is None
    assert result.draft.shopping_list is not None
    assert result.draft.shopping_list.items == []
    assert not result.draft.provenance.budget_search_attempted


def test_v1_snapshots_read_without_rewriting_history(session: Session) -> None:
    plan_data = make_plan().model_dump(mode="json")
    plan_data["schema_version"] = 1
    plan_data["request_snapshot"]["schema_version"] = 1
    plan_data.pop("shopping_list")
    request = MenuRequest.model_validate(plan_data["request_snapshot"])
    ProfileService(session).save_week_request(request)
    row = PlanRow(
        week_request_id=session.scalar(select(WeekRequestRow.id)), request_version=1,
        revision=1, state="accepted", is_active=1,
        snapshot_json=json.dumps(plan_data), created_at=plan_data["created_at"],
    )
    session.add(row)
    session.flush()
    original = row.snapshot_json
    restored = PlannerService(session).get_document(row.id)
    assert isinstance(restored, MenuPlan) and restored.schema_version == 1
    assert restored.request_snapshot.schema_version == 1
    assert restored.basket_quote is not None and restored.price_snapshot is not None
    assert shopping_list_for(restored).items[0].quantity == Decimal(3150)
    assert "Сумма покупки" in render_text(restored)
    assert row.snapshot_json == original
    draft_data = {
        "kind": "draft", "schema_version": 1,
        "request_snapshot": plan_data["request_snapshot"], "entries": plan_data["entries"][:1],
        "recipe_snapshots": plan_data["recipe_snapshots"],
    }
    draft = MenuDraft.model_validate(draft_data)
    assert draft.schema_version == 1 and draft.price_snapshot is None
    assert shopping_list_for(draft).needs[0].quantity == Decimal(150)


@pytest.mark.parametrize("version", [0, "2", True, 2.0])
def test_menu_contract_rejects_unsupported_and_coerced_versions(version: object) -> None:
    data = _fixed_request(budget_kopecks=None, store_id=None).model_dump()
    data["schema_version"] = version
    with pytest.raises(ValidationError, match="schema_version"):
        MenuRequest.model_validate(data)
