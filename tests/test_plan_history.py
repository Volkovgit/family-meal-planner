"""Durable previews, immutable revisions and atomic acceptance."""
from datetime import UTC, date, datetime, timedelta
from decimal import Decimal

import pytest
from sqlalchemy import event, select

from app.db.models import PlanRow
from app.services.contracts import (
    FamilyProfile,
    MenuDraft,
    OnHandItem,
    RecipeIngredient,
    Tool,
    ValidationResult,
)
from app.services.prices.planning import CostService
from app.services.profile.service import ProfileService
from app.services.recipes.service import CatalogService
from tests.factories import make_ingredient, make_recipe, make_store
from tests.test_planner import _fixed_cost_catalog, _fixed_request, _generate


@pytest.fixture
def planner_case(session):
    catalog = CatalogService(session)
    catalog.add_ingredient(make_ingredient())
    for tool_id in ("stove", "pot"):
        catalog.add_tool(Tool(id=tool_id, name=tool_id, kind="utensil"))
    for recipe in _fixed_cost_catalog():
        catalog.add_recipe(recipe)
    from app.services.prices.service import PricesService
    from tests.factories import make_observation

    prices = PricesService(session)
    prices.save_store(make_store())
    prices.add_observation(make_observation())
    prices.propose_mapping(1, 1, "100")
    prices.confirm_mapping(1, 1, "100")
    request = _fixed_request()
    ProfileService(session).save_profile(FamilyProfile.model_validate({
        key: value for key, value in request.model_dump().items()
        if key in FamilyProfile.model_fields and key != "schema_version"
    }))
    ProfileService(session).save_week_request(request)
    planner = CostService(session)
    result = planner.generate_for_week(request.week_key)
    assert result.status == "ready", result.reasons
    return planner, result


def test_preview_survives_new_service_without_search(session, planner_case, monkeypatch):
    planner, result = planner_case
    preview_id = planner.save_draft(result)
    session.commit()
    monkeypatch.setattr("app.services.planner.service.generate", lambda **kw: pytest.fail("new search"))
    restored = CostService(session).get_result(preview_id)
    assert restored.status == "ready"
    assert restored.plan.entries == result.plan.entries
    assert restored.plan.provenance.budget_search_attempted
    assert restored.plan.provenance.budget_search_outcome == result.plan.provenance.budget_search_outcome
    accepted_id = planner.save_plan(restored, expected_request_version=1)
    assert planner.get_document(accepted_id).entries == result.plan.entries
    assert planner.get_document(accepted_id).provenance.budget_search_attempted
    assert isinstance(planner.get_document(preview_id), MenuDraft)


def test_accept_recalculates_tampered_nutrients_and_quote(session, planner_case):
    planner, result = planner_case
    accepted_id = planner.save_plan(result)
    changed = result.model_copy(deep=True)
    changed.diagnostics.clear()
    changed.plan.entries[0].portions[0].nutrients.kcal *= 2
    changed.plan.validation = ValidationResult(ok=True)
    with pytest.raises(ValueError, match="проверку"):
        planner.save_plan(changed)
    assert planner.get_active_plan(result.plan.week_key).revision == 1
    assert planner.get_document(accepted_id).entries == result.plan.entries

    changed = result.model_copy(deep=True)
    changed.diagnostics.clear()
    changed.plan.basket_quote.total_kopecks = 0
    changed.plan.basket_quote.items.clear()
    new_id = planner.save_plan(changed)
    assert planner.get_document(new_id).basket_quote.total_kopecks == result.plan.basket_quote.total_kopecks


def test_accept_insert_failure_keeps_active_and_checks(session, planner_case):
    planner, result = planner_case
    accepted_id = planner.save_plan(result)
    planner.set_shopping_check(accepted_id, 1, True)
    session.commit()
    next_result = planner.generate_for_week(result.plan.week_key)

    def fail_insert(mapper, connection, target):
        if target.state == "accepted":
            raise RuntimeError("write failure")

    event.listen(PlanRow, "before_insert", fail_insert)
    try:
        with pytest.raises(RuntimeError, match="write failure"):
            planner.save_plan(next_result)
    finally:
        event.remove(PlanRow, "before_insert", fail_insert)
    active = session.scalar(select(PlanRow).where(PlanRow.is_active == 1))
    assert active.id == accepted_id
    assert active.state == "accepted"
    assert planner.shopping_checks(accepted_id) == {1: True}


def test_accept_respects_caller_rollback(session, planner_case):
    planner, result = planner_case
    session.commit()
    planner.save_plan(result)
    session.rollback()
    assert planner.get_active_plan(result.plan.week_key) is None


def test_stale_saved_preview_cannot_overwrite_new_acceptance(session, planner_case):
    planner, result = planner_case
    preview_id = planner.save_draft(result)
    planner.save_plan(result)
    with pytest.raises(ValueError, match="устаревшая ревизия"):
        planner.save_plan(planner.get_result(preview_id))
    with pytest.raises(ValueError, match="устаревшая ревизия"):
        planner.save_draft(result)
    with pytest.raises(ValueError, match="устаревшая ревизия"):
        planner.confirm_draft_home(preview_id)


def test_request_version_change_rejects_preview(session, planner_case):
    planner, result = planner_case
    preview_id = planner.save_draft(result)
    ProfileService(session).save_week_request(result.plan.request_snapshot, expected_version=1)
    with pytest.raises(ValueError, match="версий"):
        planner.get_result(preview_id)
    with pytest.raises(ValueError, match="версий"):
        planner.save_plan(result)


def test_home_confirmation_keeps_entries_and_old_document(session, planner_case, monkeypatch):
    planner, result = planner_case
    request = result.plan.request_snapshot.model_copy(update={
        "on_hand": [OnHandItem(ingredient_id=1, enough=True, unit="g")],
    })
    ProfileService(session).save_week_request(request)
    pending = _generate(_fixed_cost_catalog(), request)
    assert pending.status == "needs_home_confirmation"
    preview_id = planner.save_draft(pending, expected_request_version=2)
    old_json = session.get(PlanRow, preview_id).snapshot_json
    monkeypatch.setattr("app.services.planner.service.generate", lambda **kw: pytest.fail("new search"))
    confirmed = planner.confirm_draft_home(preview_id)
    assert confirmed.status == "ready"
    assert confirmed.plan.entries == pending.draft.entries
    assert (
        confirmed.plan.request_snapshot.on_hand[0].confirmed_for_qty
        == pending.draft.quote.home_items[0].needed_qty
    )
    assert session.get(PlanRow, preview_id).snapshot_json == old_json
    accepted_id = planner.save_plan(confirmed, expected_request_version=3)
    assert planner.get_document(accepted_id).basket_quote.home_confirmation_pending is False


def test_replacement_resets_changed_purchase_and_preserves_old_snapshot(session, planner_case):
    planner, result = planner_case
    accepted_id = planner.save_plan(result)
    planner.set_shopping_check(accepted_id, 1, True)
    original_json = session.get(PlanRow, accepted_id).snapshot_json
    same = planner.generate_for_week(result.plan.week_key)
    same_id = planner.save_plan(same)
    assert planner.shopping_checks(same_id) == {1: True}
    first = same.plan.entries[0]
    catalog = CatalogService(session)
    recipe = make_recipe(
        id=100, meal=first.meal, kcal_per_portion="450",
        ingredients=[RecipeIngredient(ingredient_id=1, quantity=Decimal("20000"), unit="g")],
    )
    recipe = catalog.add_recipe(recipe)
    replacement = planner.replace_entry(
        same_id, first.day, first.meal, recipe.id,
        {portion.member_id: portion.servings for portion in first.portions},
    )
    assert replacement.status == "ready", replacement.reasons
    replacement_id = planner.save_plan(replacement)
    assert planner.shopping_checks(replacement_id) == {1: False}
    assert replacement.diagnostics["shopping_checks_reset"] == "1"
    assert session.get(PlanRow, accepted_id).snapshot_json == original_json
    assert planner.get_document(same_id).entries[0].recipe_id == first.recipe_id


def test_replacement_increased_home_quantity_requires_confirmation(session, planner_case):
    planner, result = planner_case
    needed = result.plan.basket_quote.items[0].needed_qty
    request = result.plan.request_snapshot.model_copy(update={
        "on_hand": [OnHandItem(ingredient_id=1, enough=True, unit="g", confirmed_for_qty=needed)],
    })
    ProfileService(session).save_week_request(request)
    home = _generate(_fixed_cost_catalog(), request)
    accepted_id = planner.save_plan(home, expected_request_version=2)
    first = home.plan.entries[0]
    recipe = make_recipe(
        id=101, meal=first.meal, kcal_per_portion="450",
        ingredients=[RecipeIngredient(ingredient_id=1, quantity=Decimal("400"), unit="g")],
    )
    recipe = CatalogService(session).add_recipe(recipe)
    replaced = planner.replace_entry(
        accepted_id, first.day, first.meal, recipe.id,
        {portion.member_id: portion.servings for portion in first.portions},
    )
    assert replaced.status == "needs_home_confirmation"
    assert replaced.draft.quote.home_items[0].confirmation_status == "outdated"
    assert planner.get_active_plan(request.week_key).entries == home.plan.entries


def test_previous_week_history_uses_each_actual_date(session, planner_case):
    planner, result = planner_case
    request = result.plan.request_snapshot
    previous_request = request.model_copy(update={
        "week_key": "2026-W49", "start_date": date(2026, 11, 30), "shopping_date": date(2026, 11, 29),
    })
    ProfileService(session).save_week_request(previous_request)
    from app.db.models import WeekRequestRow

    previous_row = session.scalar(select(WeekRequestRow).where(WeekRequestRow.week_key == "2026-W49"))
    previous_plan = result.plan.model_copy(update={
        "week_key": "2026-W49", "request_snapshot": previous_request,
    })
    session.add(PlanRow(
        week_request_id=previous_row.id, request_version=1, revision=1,
        state="accepted", is_active=1, snapshot_json=previous_plan.model_dump_json(),
        created_at=datetime.now(UTC).isoformat(),
    ))
    session.flush()
    next_result = planner.generate_for_week(request.week_key)
    assert next_result.status == "ready", next_result.reasons
    monday = date.fromisocalendar(2026, 50, 1)
    previous_monday = monday - timedelta(days=7)
    for entry in next_result.plan.entries:
        for old_entry in previous_plan.entries:
            if entry.recipe_id == old_entry.recipe_id:
                distance = (
                    monday + timedelta(days=entry.day) - previous_monday - timedelta(days=old_entry.day)
                ).days
                assert distance >= request.no_repeat_days


def test_partial_preview_cannot_be_accepted_after_reload(session, planner_case):
    planner, result = planner_case
    accepted_id = planner.save_plan(result)
    partial = MenuDraft(
        request_snapshot=result.plan.request_snapshot,
        entries=result.plan.entries[:5],
        recipe_snapshots=result.plan.recipe_snapshots,
        price_snapshot=result.plan.price_snapshot.model_copy(deep=True),
        issues=[
            "Часть вариантов не подходит по времени готовки.",
            "Измените время готовки и повторите расчёт.",
        ],
        provenance=result.plan.provenance,
    )
    assert partial.price_snapshot is not None
    partial.price_snapshot.observations[0].price_kopecks = (
        result.plan.request_snapshot.budget_kopecks * 2
    )
    preview_id = planner.save_draft(partial)
    session.commit()
    restored = planner.get_result(preview_id)
    assert restored.status == "no_solution_found"
    assert restored.plan is None
    assert any("5 из 21" in reason for reason in restored.reasons)
    assert all(issue not in restored.reasons for issue in partial.issues)
    with pytest.raises(ValueError, match="ready"):
        planner.save_plan(restored)
    assert planner.get_active_plan(result.plan.week_key).entries == result.plan.entries
    assert planner.get_metadata(accepted_id)["state"] == "accepted"


def test_week_capacity_failure_survives_reload_without_changing_request(session, planner_case):
    planner, result = planner_case
    request = result.plan.request_snapshot.model_copy(deep=True)
    request.no_repeat_days = 4
    profile = ProfileService(session)
    settings = profile.get_profile()
    settings.no_repeat_days = 4
    profile.save_profile(settings)
    profile.save_week_request(request, expected_version=1)
    failed = planner.generate_for_week(request.week_key)
    assert failed.status == "no_solution_found"
    assert failed.draft is not None
    reasons = failed.reasons[:]
    saved_request = profile.get_week_request(request.week_key)
    preview_id = planner.save_draft(failed)
    session.commit()
    restored = planner.get_result(preview_id)
    assert restored.status == failed.status
    assert restored.diagnostics["week_feasibility"] == "impossible"
    assert all(reason in restored.reasons for reason in reasons)
    assert profile.get_week_request(request.week_key) == saved_request
    assert planner.get_active_plan(request.week_key) is None
    with pytest.raises(ValueError, match="ready"):
        planner.save_plan(restored)


def test_manual_demo_plan_and_saved_draft_cannot_be_accepted(session, planner_case):
    planner, result = planner_case
    accepted_id = planner.save_plan(result)
    original_json = session.get(PlanRow, accepted_id).snapshot_json
    forged = result.model_copy(deep=True)
    forged.diagnostics.clear()
    snapshot = forged.plan.recipe_snapshots[0]
    snapshot.recipe.source.name = "synthetic"
    assert snapshot.recipe.status == "approved"
    assert snapshot.recipe.approval_issues() == []
    forged.plan.validation = ValidationResult(ok=True)
    with pytest.raises(ValueError, match="демонстрационный рецепт"):
        planner.save_plan(forged)
    preview_id = planner.save_draft(forged)
    restored = planner.get_result(preview_id)
    assert restored.status == "no_solution_found"
    assert restored.plan is None
    assert any(issue.code == "demo_recipe" for issue in restored.draft.validation.issues)
    assert any("демонстрационный рецепт" in reason for reason in restored.reasons)
    with pytest.raises(ValueError, match="ready"):
        planner.save_plan(restored)
    assert planner.get_active_plan(result.plan.week_key).revision == 1
    assert session.get(PlanRow, accepted_id).snapshot_json == original_json


def test_demo_replacement_cannot_replace_accepted_real_menu(session, planner_case):
    planner, result = planner_case
    accepted_id = planner.save_plan(result)
    original_json = session.get(PlanRow, accepted_id).snapshot_json
    first = result.plan.entries[0]
    original = next(
        snap.recipe for snap in result.plan.recipe_snapshots if snap.recipe.id == first.recipe_id
    )
    demo = CatalogService(session).add_recipe(original.model_copy(update={
        "id": 100,
        "source": original.source.model_copy(update={"source_id": "demo-replacement"}),
    }))
    assert demo.status == "approved"
    replacement = planner.replace_entry(
        accepted_id, first.day, first.meal, demo.id,
        {portion.member_id: portion.servings for portion in first.portions},
    )
    assert replacement.status == "no_solution_found"
    assert replacement.plan is None
    assert any(issue.code == "demo_recipe" for issue in replacement.draft.validation.issues)
    with pytest.raises(ValueError, match="ready"):
        planner.save_plan(replacement)
    assert session.get(PlanRow, accepted_id).snapshot_json == original_json
    assert planner.get_active_plan(result.plan.week_key).entries == result.plan.entries


def test_historical_demo_snapshot_stays_readable_but_cannot_be_reaccepted(session, planner_case):
    planner, result = planner_case
    accepted_id = planner.save_plan(result)
    historical = result.plan.model_copy(deep=True)
    historical.recipe_snapshots[0].recipe.nutrition.source_notes = "synthetic demo"
    row = session.get(PlanRow, accepted_id)
    row.snapshot_json = historical.model_dump_json()
    session.flush()
    original_json = row.snapshot_json
    assert planner.get_document(accepted_id).recipe_snapshots[0].recipe.is_demo
    restored = planner.get_result(accepted_id)
    assert restored.status == "no_solution_found"
    assert restored.plan is None
    assert any(issue.code == "demo_recipe" for issue in restored.draft.validation.issues)
    with pytest.raises(ValueError, match="ready"):
        planner.save_plan(restored)
    assert row.snapshot_json == original_json
    assert planner.get_metadata(accepted_id)["state"] == "accepted"


@pytest.mark.parametrize("source", ["accepted", "draft"])
def test_archived_replacement_cannot_undo_new_revision(session, planner_case, source):
    planner, result = planner_case
    old_id = planner.save_plan(result) if source == "accepted" else planner.save_draft(result)
    latest = planner.generate_for_week(result.plan.week_key)
    latest_id = planner.save_plan(latest)
    original_json = session.get(PlanRow, latest_id).snapshot_json
    first = result.plan.entries[0]
    with pytest.raises(ValueError, match="устаревшая ревизия"):
        planner.replace_entry(
            old_id, first.day, first.meal, first.recipe_id,
            {portion.member_id: portion.servings for portion in first.portions},
        )
    assert session.get(PlanRow, latest_id).snapshot_json == original_json
    assert planner.get_metadata(latest_id)["state"] == "accepted"


def test_declined_replacement_keeps_active_plan_and_expires_draft(session, planner_case):
    """P0-03: отказ от замены не меняет активное меню, а черновик остаётся черновиком."""
    planner, result = planner_case
    accepted_id = planner.save_plan(result)
    original = planner.get_document(accepted_id)
    original_json = session.get(PlanRow, accepted_id).snapshot_json
    first = result.plan.entries[0]
    catalog = CatalogService(session)
    recipe = catalog.add_recipe(make_recipe(
        id=100, meal=first.meal, kcal_per_portion="450",
        ingredients=[RecipeIngredient(ingredient_id=1, quantity=Decimal("400"), unit="g")],
    ))
    replaced = planner.replace_entry(
        accepted_id, first.day, first.meal, recipe.id,
        {portion.member_id: portion.servings for portion in first.portions},
    )
    assert replaced.status in {"ready", "needs_confirmation"}, replaced.reasons
    draft_id = planner.save_draft(replaced)
    # Отказ: активным остаётся прежний план, список покупок — по нему.
    active = planner.get_active_plan(result.plan.week_key)
    assert active is not None and active.revision == original.revision
    assert planner.get_active_plan(result.plan.week_key).entries == original.entries
    assert planner.get_metadata(accepted_id)["state"] == "accepted"
    assert planner.get_metadata(draft_id)["state"] == "draft"
    assert session.get(PlanRow, accepted_id).snapshot_json == original_json
    # Принятие новой ревизии делает черновик-замену устаревшей (только чтение).
    next_result = planner.generate_for_week(result.plan.week_key)
    next_id = planner.save_plan(next_result)
    assert planner.get_metadata(next_id)["revision"] > planner.get_metadata(draft_id)["revision"]
    assert planner.get_metadata(accepted_id)["state"] == "superseded"
    with pytest.raises(ValueError, match="устаревшая ревизия"):
        planner.get_result(draft_id)


@pytest.mark.parametrize("operation", ["replacement", "reprice"])
def test_product_composition_exclusion_survives_saved_revision(session, planner_case, operation):
    from app.services.prices.service import PricesService
    from tests.factories import make_observation, make_product

    planner, initial = planner_case
    catalog = CatalogService(session)
    ingredient = catalog.list_ingredients()[0]
    catalog.update_ingredient(ingredient.model_copy(update={"composition_reviewed": True}))
    forbidden = catalog.add_ingredient(make_ingredient(
        id=0, name="Орех", aliases=["арахис"], composition_reviewed=True,
    ))
    prices = PricesService(session)
    prices.add_observation(make_observation(
        sku="100", idempotency_key="safe-reviewed",
        observed_at=datetime.now(UTC), product_snapshot=make_product(composition_reviewed=True),
    ))
    prices.add_observation(make_observation(
        sku="unsafe", price_kopecks=1, idempotency_key="unsafe",
        observed_at=datetime.now(UTC),
        product_snapshot=make_product(sku="unsafe", composition="крупа, арахис", composition_reviewed=True),
    ))
    prices.propose_mapping(1, 1, "unsafe")
    prices.confirm_mapping(1, 1, "unsafe")
    request = initial.plan.request_snapshot.model_copy(update={"excluded_ingredient_ids": [forbidden.id]})
    ProfileService(session).save_week_request(request)
    settings = ProfileService(session).get_profile()
    settings.excluded_ingredient_ids = [forbidden.id]
    ProfileService(session).save_profile(settings)
    generated = planner.generate_for_week(request.week_key)
    assert generated.status == "ready", generated.reasons
    assert generated.plan.excluded_ingredients[forbidden.id].aliases == ["арахис"]
    accepted_id = planner.save_plan(generated)
    old_json = session.get(PlanRow, accepted_id).snapshot_json
    catalog.update_ingredient(forbidden.model_copy(update={"name": "Новое имя", "aliases": []}))
    original = planner.get_document(accepted_id)
    if operation == "replacement":
        entry = original.entries[0]
        checked = planner.replace_entry(
            accepted_id, entry.day, entry.meal, entry.recipe_id,
            {portion.member_id: portion.servings for portion in entry.portions},
        )
    else:
        checked = planner.reprice(accepted_id)
    assert checked.status == "ready", checked.reasons
    assert {item.sku for item in checked.plan.basket_quote.items} == {"100"}
    assert checked.plan.excluded_ingredients == original.excluded_ingredients
    assert session.get(PlanRow, accepted_id).snapshot_json == old_json


def test_future_accepted_week_blocks_nearby_repeats(session, planner_case):
    from app.services.planner.service import _as_draft
    from app.services.planner.validate import validate_menu

    planner, future = planner_case
    planner.save_plan(future)
    earlier_request = future.plan.request_snapshot.model_copy(update={
        "week_key": "2026-W49", "start_date": date(2026, 11, 30), "shopping_date": date(2026, 11, 29),
    })
    ProfileService(session).save_week_request(earlier_request)
    catalog = CatalogService(session)
    for snapshot in future.plan.recipe_snapshots:
        recipe = snapshot.recipe
        if recipe.id in {1, 4, 7}:
            extra = recipe.model_copy(deep=True)
            extra.source.source_id = f"extra-{recipe.id}"
            catalog.add_recipe(extra.model_copy(update={"id": 0}))
    history = planner._history_recipe_ids(earlier_request)
    assert 7 in history
    invalid = _as_draft(future.plan)
    invalid.request_snapshot = earlier_request
    validation = validate_menu(invalid, earlier_request, history)
    assert any(issue.code == "repeat_window" for issue in validation.issues)
    earlier = planner.generate_for_week(earlier_request.week_key)
    assert earlier.status == "ready", earlier.reasons
    for entry in earlier.plan.entries:
        for accepted in future.plan.entries:
            if entry.recipe_id == accepted.recipe_id:
                assert abs(entry.day - (7 + accepted.day)) >= earlier_request.no_repeat_days
    planner.save_plan(earlier)
