"""Статистика использования рецептов: идемпотентная запись и агрегаты."""
from __future__ import annotations

from app.services.contracts import FamilyProfile, MenuPlan, Tool
from app.services.recipes.usage import RecipeUsageService
from tests.factories import make_ingredient, make_plan, make_request


def _seed_parents(session, plan_ids: list[int], recipe_ids: list[int]) -> None:
    from app.db.models import PlanRow, RecipeRow, WeekRequestRow

    request = WeekRequestRow(
        id=None, week_key="2026-W50", version=1, document_json="{}",
        updated_at="2026-12-06T00:00:00+00:00",
    )
    session.add(request)
    session.flush()
    for recipe_id in recipe_ids:
        session.add(RecipeRow(
            id=recipe_id, source="vkusvill", source_id=str(recipe_id),
            revision=1, status="approved", document_json="{}",
        ))
    session.flush()
    for plan_id in plan_ids:
        session.add(PlanRow(
            id=plan_id, week_request_id=request.id, request_version=1, revision=plan_id,
            state="accepted", is_active=0, snapshot_json="{}",
            created_at="2026-12-06T00:00:00+00:00",
        ))
    session.flush()


def _plan(recipe_id: int, week_key: str = "2026-W50") -> MenuPlan:
    snapshot = make_plan(make_request(week_key=week_key))
    updated = snapshot.model_copy(deep=True)
    for entry in updated.entries:
        entry.recipe_id = recipe_id
    return updated


def test_record_is_idempotent(session):
    _seed_parents(session, plan_ids=[1], recipe_ids=[1])
    plan = _plan(1)
    service = RecipeUsageService(session)
    assert service.record(plan_id=1, plan=plan) == 1
    assert service.record(plan_id=1, plan=plan) == 0
    session.flush()
    assert service.stats()[1].times_used == 1


def test_stats_count_plans_and_weeks(session):
    _seed_parents(session, plan_ids=[1, 2, 3], recipe_ids=[1, 2])
    service = RecipeUsageService(session)
    service.record(plan_id=1, plan=_plan(1, "2026-W50"))
    service.record(plan_id=2, plan=_plan(1, "2026-W51"))
    service.record(plan_id=3, plan=_plan(2, "2026-W51"))
    session.flush()
    stats = service.stats()
    assert stats[1].times_used == 2
    assert stats[1].weeks == ["2026-W50", "2026-W51"]
    assert stats[2].times_used == 1


def test_save_plan_writes_usage_events(session, monkeypatch):
    """Принятие плана через PlannerService.save_plan пишет журнал использования."""
    from app.services.planner.service import PlannerService
    from app.services.profile.service import ProfileService
    from app.services.recipes.service import CatalogService
    from tests.test_planner import _fixed_cost_catalog, _fixed_request

    catalog = CatalogService(session)
    catalog.add_ingredient(make_ingredient())
    for tool_id in ("stove", "pot"):
        catalog.add_tool(Tool(id=tool_id, name=tool_id, kind="utensil"))
    for recipe in _fixed_cost_catalog():
        catalog.add_recipe(recipe)
    request = _fixed_request()
    ProfileService(session).save_profile(FamilyProfile.model_validate({
        key: value for key, value in request.model_dump().items()
        if key in FamilyProfile.model_fields and key != "schema_version"
    }))
    ProfileService(session).save_week_request(request)

    planner = PlannerService(session)
    result = planner.generate_for_week(request.week_key)
    assert result.status == "ready", result.reasons
    plan_id = planner.save_plan(result, expected_request_version=1)
    assert plan_id > 0

    stats = RecipeUsageService(session).stats()
    used = {entry.recipe_id for entry in result.plan.entries if entry.recipe_id is not None}
    assert set(stats) == used
    assert all(stat.times_used == 1 for stat in stats.values())
