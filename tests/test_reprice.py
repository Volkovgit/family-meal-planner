"""Переоценка immutable-ревизий на настоящей SQLite, без сети и нового поиска."""
from __future__ import annotations

from datetime import UTC, datetime, timedelta
from decimal import Decimal
from typing import cast

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from sqlalchemy import select
from sqlalchemy.orm import Session, sessionmaker

from app.db.models import PlanRow
from app.services.contracts import (
    MEALS,
    MenuDraft,
    MenuPlan,
    OnHandItem,
    PortionRules,
    PriceSnapshot,
    RecipeSnapshot,
    Tool,
)
from app.services.planner.portions import build_entry
from app.services.planner.reprice import reprice
from app.services.planner.service import PlannerService, _as_draft
from app.services.prices.planning import CostService
from app.services.prices.service import PricesService
from app.services.profile.service import ProfileService
from app.services.recipes.service import CatalogService
from app.web.routes import pages, revisions
from app.web.security import LocalOnlyMiddleware
from tests.factories import make_ingredient, make_observation, make_recipe, make_request, make_store


@pytest.fixture()
def reprice_case(session: Session) -> tuple[PlannerService, int]:
    catalog = CatalogService(session)
    ingredient = catalog.add_ingredient(make_ingredient())
    tools = {key: Tool(id=key, name=key, kind="utensil") for key in ("stove", "pot")}
    for tool in tools.values():
        catalog.add_tool(tool)
    request = make_request(
        shopping_date=datetime.now(UTC).date(), no_repeat_days=3, budget_kopecks=30000,
        members=[{"id": "m1", "label": "Аня", "kcal_target": Decimal(1800)},
                 {"id": "m2", "label": "Борис", "kcal_target": Decimal(1800)}],
    )
    snapshots = []
    recipes = {}
    for index, (meal, kcal) in enumerate(zip(MEALS, ("450", "600", "450"), strict=True)):
        for variant in range(3):
            recipe = catalog.add_recipe(make_recipe(
                id=index * 3 + variant + 1, meal=meal, kcal_per_portion=kcal,
                portion_rules=PortionRules(min=Decimal("1.25"), max=Decimal("1.25"),
                                          step=Decimal("0.25")),
            ))
            recipe.metadata.total_min = None if variant == 0 else 600
            recipe.metadata.active_min = None if variant == 0 else 600
            snapshots.append(RecipeSnapshot(recipe=recipe, ingredients={ingredient.id: ingredient},
                                            tools=tools))
            recipes[meal, variant] = recipe
    prices = PricesService(session)
    prices.save_store(make_store())
    prices.add_observation(make_observation(observed_at=datetime.now(UTC), idempotency_key="initial"))
    prices.propose_mapping(1, 1, "100")
    prices.confirm_mapping(1, 1, "100")
    ProfileService(session).save_week_request(request)
    draft = MenuDraft(
        request_snapshot=request, recipe_snapshots=snapshots,
        entries=[build_entry(recipes[meal, day % 3], day, meal,
                             {member.id: Decimal("1.25") for member in request.members})
                 for day in range(7) for meal in MEALS],
        price_snapshot=prices.build_snapshot(1, request.shopping_date, True),
    )
    service = CostService(session)
    result = service._evaluate(draft)
    assert result.status == "ready", result.reasons
    return service, service.save_plan(result, expected_request_version=1)


def _original(service: PlannerService, plan_id: int) -> MenuPlan:
    document = service.get_document(plan_id)
    assert isinstance(document, MenuPlan)
    return document


def _prices(service: PlannerService, plan_id: int) -> PriceSnapshot:
    request = service.get_document(plan_id).request_snapshot
    assert request.store_id is not None
    return PricesService(service._session).build_snapshot(
        request.store_id, request.shopping_date, request.loyalty_card_enabled,
    )


def test_fresh_observation_reprices_same_menu_and_accepts_new_revision(
    session: Session, reprice_case: tuple[PlannerService, int], monkeypatch: pytest.MonkeyPatch,
) -> None:
    service, accepted_id = reprice_case
    original = _original(service, accepted_id)
    old_json = cast(PlanRow, session.get(PlanRow, accepted_id)).snapshot_json
    PricesService(session).set_manual_price(1, "100", 10001, None)
    # Ни изменённый каталог, ни текущий профиль не заменяют сохранённые снимки меню.
    catalog = CatalogService(session)
    recipe = catalog.get_recipe(original.recipe_snapshots[0].recipe.id)
    recipe.title_ru = "Изменённая текущая карточка"
    catalog.update_recipe(recipe)
    monkeypatch.setattr("app.services.planner.service.generate", lambda **kw: pytest.fail("new search"))
    result = reprice(service, accepted_id)
    assert result.status == "ready", result.reasons
    assert result.plan is not None
    assert result.plan.entries == original.entries
    assert result.plan.recipe_snapshots == original.recipe_snapshots
    assert result.plan.request_snapshot == original.request_snapshot
    assert result.plan.basket_quote.total_kopecks == 30003
    assert result.plan.basket_quote.budget_status == "within_allowance"
    assert result.plan.provenance.mode == "reprice"
    assert not result.plan.provenance.budget_search_attempted
    assert result.plan.provenance.budget_search_outcome == "not_attempted"
    assert result.plan.provenance.reserve_reason is not None
    assert "переоцен" in result.plan.provenance.reserve_reason.casefold()
    assert result.diagnostics == {"request_version": "1", "base_active_id": str(accepted_id)}
    preview_id = service.save_draft(result)
    assert session.scalar(select(PlanRow.id).where(PlanRow.is_active == 1)) == accepted_id
    restored = service.get_result(preview_id)
    assert restored.plan is not None and restored.plan.provenance.mode == "reprice"
    next_id = service.save_plan(restored)
    assert next_id != accepted_id
    assert _original(service, next_id).basket_quote.total_kopecks == 30003
    assert cast(PlanRow, session.get(PlanRow, accepted_id)).snapshot_json == old_json
    assert service.get_document(accepted_id) == original


@pytest.mark.parametrize("problem", ["missing", "stale", "over_limit"])
def test_unusable_fresh_prices_cannot_replace_active(
    session: Session, reprice_case: tuple[PlannerService, int], problem: str,
) -> None:
    service, accepted_id = reprice_case
    prices = _prices(service, accepted_id)
    if problem == "missing":
        prices.observations.clear()
    elif problem == "stale":
        prices.observations[0].observed_at = prices.as_of - timedelta(days=30)
    else:
        prices.observations[0].price_kopecks = 20000
    before = service.get_document(accepted_id).model_dump_json()
    result = reprice(service, accepted_id, prices)
    assert result.status == ("no_solution_found" if problem == "over_limit" else "needs_data")
    assert result.plan is None and result.draft is not None
    assert result.draft.quote is not None
    if problem == "over_limit":
        assert result.draft.quote.total_kopecks == 60000
    else:
        assert result.draft.quote.total_kopecks is None
    preview_id = service.save_draft(result)
    with pytest.raises(ValueError, match="ready"):
        service.save_plan(service.get_result(preview_id))
    assert session.scalar(select(PlanRow.id).where(PlanRow.is_active == 1)) == accepted_id
    assert service.get_document(accepted_id).model_dump_json() == before


def test_changed_request_rejects_reprice(reprice_case: tuple[PlannerService, int]) -> None:
    service, accepted_id = reprice_case
    request = service.get_document(accepted_id).request_snapshot
    ProfileService(service._session).save_week_request(request, expected_version=1)
    with pytest.raises(ValueError, match="версий"):
        reprice(service, accepted_id)


@pytest.mark.parametrize("mismatch", ["store", "channel", "date", "card", "observation", "mapping"])
def test_explicit_incompatible_snapshot_rejected(
    reprice_case: tuple[PlannerService, int], mismatch: str,
) -> None:
    service, accepted_id = reprice_case
    prices = _prices(service, accepted_id)
    if mismatch == "store":
        prices.store_context.id = 2
    elif mismatch == "channel":
        prices.store_context.channel = "delivery"
    elif mismatch == "date":
        prices.shopping_date += timedelta(days=1)
    elif mismatch == "card":
        prices.loyalty_card_enabled = False
    elif mismatch == "observation":
        prices.observations[0].store_id = 2
    else:
        prices.mappings[0].store_id = 2
    with pytest.raises(ValueError, match="снимок цен не соответствует"):
        reprice(service, accepted_id, prices)


def test_repeated_reprice_does_not_mutate_source_or_explicit_prices(
    reprice_case: tuple[PlannerService, int],
) -> None:
    service, accepted_id = reprice_case
    before = service.get_document(accepted_id).model_dump_json()
    prices = _prices(service, accepted_id)
    prices_json = prices.model_dump_json()
    first = reprice(service, accepted_id, prices)
    second = reprice(service, accepted_id, prices)
    assert first.plan is not None and second.plan is not None
    assert first.plan.basket_quote == second.plan.basket_quote
    assert first.plan.entries == second.plan.entries
    first.plan.entries.clear()
    first.plan.price_snapshot.observations.clear()
    assert len(second.plan.entries) == 21
    assert second.plan.price_snapshot.observations
    assert service.get_document(accepted_id).model_dump_json() == before
    assert prices.model_dump_json() == prices_json


@pytest.mark.parametrize("confirmed", [False, True])
def test_home_confirmation_preserved_and_rechecked(
    reprice_case: tuple[PlannerService, int], confirmed: bool,
) -> None:
    service, accepted_id = reprice_case
    original = _original(service, accepted_id)
    needed = original.basket_quote.items[0].needed_qty
    request = original.request_snapshot.model_copy(update={"on_hand": [OnHandItem(
        ingredient_id=1, enough=True, unit="g", confirmed_for_qty=needed if confirmed else needed - 1,
    )]})
    ProfileService(service._session).save_week_request(request, expected_version=1)
    draft = _as_draft(original)
    draft.request_snapshot = request
    preview_id = service.save_draft(draft, expected_request_version=2)
    # Домашняя позиция не требует цены, но требует прежнего подтверждённого объёма.
    prices = _prices(service, preview_id)
    prices.observations.clear()
    result = reprice(service, preview_id, prices)
    assert result.status == ("ready" if confirmed else "needs_home_confirmation")
    document = result.plan or result.draft
    assert document is not None and document.request_snapshot.on_hand == request.on_hand
    quote = document.basket_quote if isinstance(document, MenuPlan) else document.quote
    assert quote is not None and quote.total_kopecks == 0
    assert quote.home_items[0].needed_qty == needed
    assert quote.home_confirmation_pending is not confirmed
    assert document.entries == original.entries


def test_old_preview_and_superseded_plan_cannot_be_repriced(
    reprice_case: tuple[PlannerService, int],
) -> None:
    service, accepted_id = reprice_case
    result = reprice(service, accepted_id)
    preview_id = service.save_draft(result)
    service.save_plan(service.get_result(preview_id))
    for plan_id in (accepted_id, preview_id):
        with pytest.raises(ValueError, match="устаревшая ревизия"):
            reprice(service, plan_id)


def test_web_reprice_persists_preview_and_checks_csrf_version(
    session: Session, session_factory: sessionmaker[Session], reprice_case: tuple[PlannerService, int],
) -> None:
    service, accepted_id = reprice_case
    old = service.get_document(accepted_id)
    PricesService(session).set_manual_price(1, "100", 10001, None)
    session.commit()
    app = FastAPI()
    app.state.session_factory = session_factory
    app.add_middleware(LocalOnlyMiddleware)
    app.include_router(pages.router)
    app.include_router(revisions.router)
    with TestClient(app, base_url="http://127.0.0.1", client=("127.0.0.1", 50000)) as http:
        assert http.get(f"/preview?id={accepted_id}", follow_redirects=False).status_code == 303
        data = {"plan_id": str(accepted_id), "version": "1"}
        assert http.post("/reprice", data=data).status_code == 403
        data["csrf_token"] = http.cookies["mp_csrf"]
        assert http.post("/reprice", data={**data, "version": "2"}).status_code == 409
        response = http.post("/reprice", data=data, follow_redirects=False)
        assert response.status_code == 303, response.text
        preview_id = int(response.headers["location"].split("id=", 1)[1])
    session.expire_all()
    document = service.get_document(preview_id)
    assert isinstance(document, MenuDraft)
    assert document.quote is not None and document.quote.total_kopecks == 30003
    assert document.entries == old.entries
    assert service.get_document(accepted_id) == old
    assert session.scalar(select(PlanRow.id).where(PlanRow.is_active == 1)) == accepted_id


def test_reprice_historical_demo_menu_cannot_create_ready_plan(
    session: Session, reprice_case: tuple[PlannerService, int],
) -> None:
    service, accepted_id = reprice_case
    historical = _original(service, accepted_id).model_copy(deep=True)
    historical.recipe_snapshots[0].recipe.source.source_id = "demo-historical"
    row = session.get(PlanRow, accepted_id)
    assert row is not None
    row.snapshot_json = historical.model_dump_json()
    session.flush()
    original_json = row.snapshot_json
    result = reprice(service, accepted_id, _prices(service, accepted_id))
    assert result.status == "no_solution_found"
    assert result.plan is None
    assert result.draft is not None and result.draft.validation is not None
    assert any(issue.code == "demo_recipe" for issue in result.draft.validation.issues)
    with pytest.raises(ValueError, match="ready"):
        service.save_plan(result)
    assert row.snapshot_json == original_json
    assert service.get_metadata(accepted_id)["state"] == "accepted"
