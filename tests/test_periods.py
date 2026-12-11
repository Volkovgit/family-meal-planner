"""Calendar periods across contracts, persisted menus, shopping and PDF."""
from __future__ import annotations

import json
from datetime import date, timedelta
from decimal import Decimal
from pathlib import Path

import pymupdf
import pytest
from pydantic import ValidationError
from sqlalchemy.orm import Session

from app.db.models import PlanRow
from app.services.contracts import (
    MEALS,
    FamilyProfile,
    MenuDraft,
    MenuEntry,
    MenuPeriod,
    MenuPlan,
    MenuRequest,
    RecipeIngredient,
    Tool,
    WishMustServe,
)
from app.services.planner.service import PlannerService
from app.services.planner.validate import validate_menu
from app.services.profile.service import ProfileService
from app.services.recipes.service import CatalogService
from app.services.report import render_html, render_pdf, render_text
from app.services.shopping.requirements import shopping_list_for
from tests.factories import make_ingredient, make_plan, make_recipe, make_request
from tests.test_planner import _fixed_cost_catalog


def seed_period_catalog(session: Session) -> None:
    catalog = CatalogService(session)
    catalog.add_ingredient(make_ingredient())
    for tool_id in ("stove", "pot"):
        catalog.add_tool(Tool(id=tool_id, name=tool_id, kind="utensil"))
    for recipe in _fixed_cost_catalog():
        catalog.add_recipe(recipe)
    ProfileService(session).save_profile(FamilyProfile(
        members=[{"id": "m1", "label": "Анна", "kcal_target": Decimal(1800)},
                 {"id": "m2", "label": "Борис", "kcal_target": Decimal(1800)}],
        restrictions_answered=True, tools_answered=True,
        available_tool_ids=["stove", "pot"], no_repeat_days=3,
    ))


@pytest.mark.parametrize(("start", "duration", "end"), [
    ("2026-01-29", 7, "2026-02-04"),
    ("2026-12-29", 7, "2027-01-04"),
    ("2026-02-01", 31, "2026-03-03"),
    ("2028-02-01", 31, "2028-03-02"),
    ("2026-04-15", 31, "2026-05-15"),
    ("2026-12-29", 31, "2027-01-28"),
])
def test_exact_calendar_period_preserves_start_and_crosses_boundaries(start, duration, end):
    period = MenuPeriod.model_validate({"start_date": start, "duration_days": duration})
    assert period.start_date.isoformat() == start
    assert period.end_date.isoformat() == end
    assert period.slot_count == duration * 3
    dates = [period.day_date(day) for day in range(duration)]
    assert dates == [date.fromisoformat(start) + timedelta(days=day) for day in range(duration)]
    assert MenuPeriod.from_key(period.key) == period
    with pytest.raises(ValueError, match="вне периода"):
        period.day_date(duration)


@pytest.mark.parametrize("duration", [0, 8, 28, 29, 30, 32])
def test_period_rejects_calendar_month_lengths(duration):
    with pytest.raises(ValidationError):
        MenuPeriod(start_date=date(2026, 2, 1), duration_days=duration)


@pytest.mark.parametrize("version", [1, 2])
def test_legacy_iso_week_keeps_monday_in_previous_year(version):
    payload = make_request(week_key="2020-W01").model_dump(mode="json")
    payload.pop("start_date")
    payload.pop("duration_days")
    payload["schema_version"] = version
    restored = MenuRequest.model_validate(payload)
    assert restored.start_date == date(2019, 12, 30)
    assert restored.end_date == date(2020, 1, 5)
    assert restored.duration_days == 7
    assert restored.week_key == "2020-W01"


def test_period_limits_entries_wishes_and_complete_plan():
    week = make_request()
    with pytest.raises(ValidationError, match="вне периода"):
        MenuDraft(request_snapshot=week, entries=[MenuEntry(day=7, meal="uzhin")])
    with pytest.raises(ValidationError, match="вне периода"):
        MenuRequest.model_validate({
            **week.model_dump(), "wishes": [WishMustServe(recipe_id=1, day=7, meal="uzhin")],
        })
    month = MenuRequest.model_validate({
        **week.model_dump(exclude={"week_key"}), "start_date": "2026-12-29", "duration_days": 31,
        "wishes": [WishMustServe(recipe_id=1, day=30, meal="uzhin")],
    })
    assert MenuDraft(request_snapshot=month, entries=[MenuEntry(day=30, meal="uzhin")]).entries[0].day == 30
    with pytest.raises(ValidationError):
        MenuEntry(day=31, meal="uzhin")
    plan = make_plan()
    for entries in (plan.entries[:-1], [*plan.entries[:-1], plan.entries[0]]):
        with pytest.raises(ValidationError, match="21 уникальных"):
            MenuPlan.model_validate({**plan.model_dump(), "entries": entries})
    with pytest.raises(ValidationError, match="не соответствует"):
        MenuRequest.model_validate({**week.model_dump(), "start_date": "2026-12-08"})


@pytest.mark.parametrize("duration", [7, 31])
def test_generate_accept_replace_last_day_shopping_and_pdf(session: Session, tmp_path: Path, duration: int):
    seed_period_catalog(session)
    profiles = ProfileService(session)
    request = profiles.new_week_request(start_date=date(2026, 12, 29), duration_days=duration)
    profiles.save_week_request(request)
    planner = PlannerService(session)
    result = planner.generate_for_week(request.week_key, deadline_s=5)
    assert result.status == "ready", result.reasons
    assert result.plan is not None
    assert len(result.plan.entries) == request.slot_count
    assert {(entry.day, entry.meal) for entry in result.plan.entries} == {
        (day, meal) for day in range(duration) for meal in MEALS
    }
    assert validate_menu(result.plan, request).ok
    draft_id = planner.save_draft(result)
    accepted_id = planner.save_plan(planner.get_result(draft_id))
    before = planner.get_document(accepted_id)
    original_json = session.get(PlanRow, accepted_id).snapshot_json
    assert json.loads(original_json)["schema_version"] == 3
    assert json.loads(original_json)["request_snapshot"]["start_date"] == "2026-12-29"
    assert json.loads(original_json)["request_snapshot"]["duration_days"] == duration
    assert shopping_list_for(before).items[0].quantity == Decimal(375) * duration
    replacement = CatalogService(session).add_recipe(make_recipe(
        id=100, title="Последний завтрак", kcal_per_portion="450",
        ingredients=[RecipeIngredient(ingredient_id=1, quantity=Decimal(400), unit="g")],
    ))
    slot = next(entry for entry in before.entries if entry.day == duration - 1 and entry.meal == "zavtrak")
    changed = planner.replace_entry(
        accepted_id, duration - 1, "zavtrak", replacement.id,
        {portion.member_id: portion.servings for portion in slot.portions},
    )
    assert changed.status == "ready", changed.reasons
    replacement_id = planner.save_plan(changed)
    after = planner.get_document(replacement_id)
    assert after.request_snapshot.start_date == request.start_date
    assert after.request_snapshot.duration_days == duration
    assert len(after.entries) == duration * 3
    last = next(entry for entry in after.entries if entry.day == duration - 1 and entry.meal == "zavtrak")
    assert last.recipe_id == replacement.id
    assert [entry for entry in after.entries if entry is not last] == [
        entry for entry in before.entries if entry is not slot
    ]
    assert shopping_list_for(after).items[0].quantity == Decimal(375) * duration + Decimal(125)
    planner.set_shopping_check(replacement_id, 1, True)
    assert planner.shopping_checks(replacement_id) == {1: True}
    assert session.get(PlanRow, accepted_id).snapshot_json == original_json
    with pytest.raises(ValueError, match="слот не найден"):
        planner.replace_entry(replacement_id, duration, "zavtrak", replacement.id, {"m1": Decimal(1)})
    text = render_text(after)
    html = render_html(after)
    assert f"Меню на {duration} {'день' if duration == 31 else 'дней'}" in text
    assert request.day_label(duration - 1) in text and request.day_label(duration - 1) in html
    path = render_pdf(after, tmp_path / f"period-{duration}.pdf")
    with pymupdf.open(path) as pdf:
        pdf_text = " ".join(page.get_text() for page in pdf)
        assert request.end_date.strftime("%d.%m.%Y") in pdf_text
        assert "Последний завтрак" in pdf_text
        assert str(375 * duration + 125) in pdf_text
        for page in pdf:
            for x0, _, x1, _, word, *_ in page.get_text("words"):
                assert 32 <= x0 < x1 <= page.rect.width - 32, word


def test_overlapping_short_plan_does_not_block_month_generation(session: Session):
    """План на 7 дней с тем же началом не считается «прошлым» для месяца (E2E-новый).

    Раньше `_history_recipe_ids` включал дни пересекающегося плана внутрь
    текущего периода: замена блюда в месячном меню падала на repeat_window.
    """
    seed_period_catalog(session)
    profiles = ProfileService(session)
    short = profiles.new_week_request(start_date=date(2026, 12, 20), duration_days=7)
    profiles.save_week_request(short)
    month = profiles.new_week_request(start_date=date(2026, 12, 20), duration_days=31)
    profiles.save_week_request(month)
    planner = PlannerService(session)
    short_plan = planner.generate_for_week(short.week_key, deadline_s=5)
    assert short_plan.status == "ready", short_plan.reasons
    planner.save_plan(short_plan)
    month_plan = planner.generate_for_week(month.week_key, deadline_s=5)
    assert month_plan.status == "ready", month_plan.reasons
    planner.save_plan(month_plan)
    history = planner._history_recipe_ids(month_plan.plan.request_snapshot)
    assert all(not 0 <= offset < month.duration_days for offset in history)


def test_month_history_uses_last_date_and_future_absolute_offsets(session: Session):
    seed_period_catalog(session)
    profiles = ProfileService(session)
    request = profiles.new_week_request(start_date=date(2026, 12, 20), duration_days=31)
    profiles.save_week_request(request)
    planner = PlannerService(session)
    month = planner.generate_for_week(request.week_key, deadline_s=5)
    assert month.status == "ready", month.reasons
    planner.save_plan(month)
    following = profiles.new_week_request(start_date=date(2027, 1, 20), duration_days=7)
    history = planner._history_recipe_ids(following)
    assert set(history) == {-2, -1}
    assert set(history[-1]) == {str(entry.recipe_id) for entry in month.plan.entries if entry.day == 30}
    earlier = profiles.new_week_request(start_date=date(2026, 12, 12), duration_days=7)
    history = planner._history_recipe_ids(earlier)
    assert set(history) == {8}
    assert set(history[8]) == {str(entry.recipe_id) for entry in month.plan.entries if entry.day == 0}


@pytest.mark.parametrize("version", [1, 2])
def test_legacy_accepted_snapshot_can_create_version_three_revision(session: Session, version: int):
    seed_period_catalog(session)
    profiles = ProfileService(session)
    request = profiles.new_week_request("2026-W50")
    profiles.save_week_request(request)
    planner = PlannerService(session)
    generated = planner.generate_for_week(request.week_key, deadline_s=5)
    assert generated.status == "ready", generated.reasons
    accepted_id = planner.save_plan(generated)
    row = session.get(PlanRow, accepted_id)
    legacy = json.loads(row.snapshot_json)
    legacy["schema_version"] = version
    legacy["request_snapshot"]["schema_version"] = version
    legacy["request_snapshot"].pop("start_date")
    legacy["request_snapshot"].pop("duration_days")
    original_json = json.dumps(legacy, ensure_ascii=False)
    row.snapshot_json = original_json
    session.flush()
    old = planner.get_active_plan(request.week_key)
    assert old.schema_version == version
    assert old.request_snapshot.start_date == date(2026, 12, 7)
    replacement = CatalogService(session).add_recipe(make_recipe(
        id=100, title="Замена старого меню", kcal_per_portion="450",
    ))
    changed = planner.replace_entry(
        accepted_id, 6, "zavtrak", replacement.id, {"m1": Decimal("1.25"), "m2": Decimal("1.25")},
    )
    assert changed.status == "ready", changed.reasons
    preview_id = planner.save_draft(changed)
    new_id = planner.save_plan(planner.get_result(preview_id))
    new = planner.get_document(new_id)
    assert new.schema_version == 3 and new.request_snapshot.schema_version == 3
    assert new.request_snapshot.start_date == old.request_snapshot.start_date
    assert session.get(PlanRow, accepted_id).snapshot_json == original_json


@pytest.mark.parametrize("key", [
    "2026-49", "2026-W99", "29-W49", "2026-W49-", "2026-13-05-P7", "2026-01-05-P8",
])
def test_period_key_rejects_bad_format_with_russian_text(key: str):
    """E2E-05: кривой ключ — доменная ошибка с понятным текстом, не разбор кода."""
    with pytest.raises(ValueError, match=r"Ключ периода должен быть вида 2026-W49"):
        MenuPeriod.from_key(key)


@pytest.mark.parametrize(("key", "start", "duration"), [
    ("2026-W49", "2026-11-30", 7),
    ("2020-W01", "2019-12-30", 7),
    ("2026-01-05-P7", "2026-01-05", 7),
    ("2026-01-05-P31", "2026-01-05", 31),
])
def test_period_key_accepts_both_formats(key: str, start: str, duration: int):
    period = MenuPeriod.from_key(key)
    assert (period.start_date.isoformat(), period.duration_days) == (start, duration)
