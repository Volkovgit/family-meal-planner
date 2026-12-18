"""Потребительские проверки CLI: точные деньги и безопасные параметры."""
from __future__ import annotations

import json
from decimal import Decimal
from pathlib import Path

import pytest
import typer
from typer.testing import CliRunner

from app.cli import app
from app.commands.common import money_kopecks
from tests.test_reprice import reprice_case as reprice_case


@pytest.fixture(autouse=True)
def isolate_cli_bootstrap(monkeypatch):
    monkeypatch.setattr("app.cli._bootstrap", lambda: None)


@pytest.mark.parametrize(("text", "expected"), [("99.99", 9999), ("0.01", 1), ("100,15", 10015)])
def test_money_keeps_every_kopeck(text: str, expected: int) -> None:
    assert money_kopecks(text) == expected


@pytest.mark.parametrize("text", ["1.005", "NaN", "Infinity", "-1", "нет"])
def test_money_rejects_fractional_kopecks_and_nonfinite(text: str) -> None:
    with pytest.raises(typer.BadParameter):
        money_kopecks(text)


def test_serve_refuses_external_bind_without_lan_access(monkeypatch: pytest.MonkeyPatch) -> None:
    from app.config import DEFAULTS, Settings

    settings = Settings(values={**DEFAULTS, "lan_access": False})
    monkeypatch.setattr("app.cli.load_settings", lambda: settings)
    result = CliRunner().invoke(app, ["serve", "--host", "0.0.0.0"])
    assert result.exit_code == 1
    assert "lan_access = true" in result.output


def test_serve_accepts_private_lan_bind_when_enabled(monkeypatch: pytest.MonkeyPatch) -> None:
    import uvicorn

    from app.config import DEFAULTS, Settings

    settings = Settings(values={**DEFAULTS, "lan_access": True})
    monkeypatch.setattr("app.cli.load_settings", lambda: settings)
    launched: dict[str, object] = {}

    def fake_run(app_path: str, *, host: str, port: int, log_level: str) -> None:
        launched.update(app=app_path, host=host, port=port, log_level=log_level)

    monkeypatch.setattr(uvicorn, "run", fake_run)
    result = CliRunner().invoke(app, ["serve", "--host", "192.168.3.198", "--port", "8123"])
    assert result.exit_code == 0, result.output
    assert launched == {
        "app": "app.main:app", "host": "192.168.3.198", "port": 8123, "log_level": "info",
    }


def test_catalog_cli_starts_with_migrated_empty_database(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    from app.config import DEFAULTS, Settings

    settings = Settings(values={**DEFAULTS, "db_path": str(tmp_path / "cli.db"),
                                "backup_dir": str(tmp_path / "backups"), "backup_keep": 8})
    monkeypatch.setattr("app.commands.common.load_settings", lambda: settings)
    result = CliRunner().invoke(app, ["recipes", "stats"])
    assert result.exit_code == 0, result.output
    assert '"zavtrak": 20' in result.output


def test_manual_price_requires_product_and_preserves_kopecks(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    from sqlalchemy import select

    from app.config import DEFAULTS, Settings
    from app.db.models import JobLogRow, PriceObservationRow
    from app.db.session import make_engine, make_session_factory, session_scope
    from app.services.contracts import StoreProduct
    from app.services.prices.service import PricesService
    from tests.factories import make_store

    settings = Settings(values={**DEFAULTS, "db_path": str(tmp_path / "price.db"),
                                "backup_dir": str(tmp_path / "backups"), "backup_keep": 8})
    monkeypatch.setattr("app.commands.common.load_settings", lambda: settings)
    from app.db.migrate import initialize_database

    initialize_database(settings)
    setup_engine = make_engine(settings.path("db_path"))
    with session_scope(make_session_factory(setup_engine)) as session:
        store = PricesService(session).save_store(make_store())
    setup_engine.dispose()
    product_file = tmp_path / "product.json"
    product_file.write_text(StoreProduct(sku="test", name="Молоко", unit="ml", sale_kind="pack",
                                        pack_qty=Decimal("900")).model_dump_json(), encoding="utf-8")
    result = CliRunner().invoke(app, ["prices", "set", "--store-id", str(store.id), "--sku", "test",
                                      "--price-rub", "99.99", "--kind", "loyalty",
                                      "--product-file", str(product_file)])
    assert result.exit_code == 0, result.output
    update = CliRunner().invoke(app, ["prices", "update", "--store-id", str(store.id)])
    assert update.exit_code == 2, update.output
    engine = make_engine(settings.path("db_path"))
    with session_scope(make_session_factory(engine)) as session:
        observation = session.scalar(select(PriceObservationRow))
        assert observation is not None
        assert observation.price_kopecks == 9999
        assert '"loyalty_applicable":true' in observation.document_json
        job = session.scalar(select(JobLogRow).where(JobLogRow.job == f"prices_refresh:{store.id}"))
        assert job is not None and job.status == "partial" and job.finished_at is not None
        assert "Нет подтверждённых товаров" in job.details_json
    engine.dispose()


@pytest.mark.parametrize("field", ["name", "source_id"])
def test_recipe_edit_rejects_source_identity_change(tmp_path, monkeypatch, session_factory, field):
    from app.db.models import RecipeRow
    from app.db.session import session_scope
    from app.services.recipes.service import CatalogService
    from tests.factories import make_recipe

    monkeypatch.setattr("app.commands.recipes._factory", lambda: session_factory)
    with session_scope(session_factory) as session:
        recipe = CatalogService(session).add_recipe(make_recipe())
    changed = recipe.model_copy(deep=True)
    setattr(changed.source, field, "other")
    path = tmp_path / "edit.json"
    path.write_text(changed.model_dump_json(), encoding="utf-8")
    result = CliRunner().invoke(app, ["recipes", "edit", "--file", str(path)])
    assert result.exit_code != 0
    assert isinstance(result.exception, ValueError)
    assert "source.name/source_id" in str(result.exception)
    with session_scope(session_factory) as session:
        row = session.get(RecipeRow, recipe.id)
        assert (row.source, row.source_id, row.revision) == (
            recipe.source.name, recipe.source.source_id, recipe.revision,
        )
        assert CatalogService(session).get_recipe(recipe.id) == recipe


def test_request_cli_uses_settings_without_reentering_family(tmp_path, monkeypatch, session_factory):
    from app.db.session import session_scope
    from app.services.contracts import FamilyProfile, LocationQuery
    from app.services.profile.service import ProfileService

    monkeypatch.setattr("app.commands.plan._factory", lambda: session_factory)
    runner = CliRunner()
    profile_file = tmp_path / "profile.json"
    profile = FamilyProfile(
        members=[{"id": "anna", "label": "Анна", "kcal_target": Decimal(1800)}],
        restrictions_answered=True, tools_answered=True,
    )
    profile_file.write_text(profile.model_dump_json(), encoding="utf-8")
    assert runner.invoke(app, ["profile", "init", "--file", str(profile_file)]).exit_code == 0
    request_file = tmp_path / "request.json"
    request_file.write_text(json.dumps({"week_key": "2026-W50", "seed": 17}), encoding="utf-8")
    saved = runner.invoke(app, ["profile", "request", "--file", str(request_file)])
    assert saved.exit_code == 0, saved.output
    profile.members[0].kcal_target = Decimal(2200)
    profile.members.append(profile.members[0].model_copy(update={"id": "child", "label": "Ребёнок"}))
    profile.excluded_ingredient_ids = [9]
    profile.location_query = LocationQuery(address="Москва, Домашняя 1")
    profile_file.write_text(profile.model_dump_json(), encoding="utf-8")
    assert runner.invoke(app, ["profile", "init", "--file", str(profile_file)]).exit_code == 0
    updated = runner.invoke(app, [
        "profile", "request", "--file", str(request_file), "--expected-version", "1",
    ])
    assert updated.exit_code == 0, updated.output
    with session_scope(session_factory) as session:
        request, version = ProfileService(session).get_week_request("2026-W50")
        assert version == 2 and request.seed == 17
        assert [(member.id, member.kcal_target) for member in request.members] == [
            ("anna", Decimal(2200)), ("child", Decimal(2200)),
        ]
        assert request.excluded_ingredient_ids == [9]
        assert request.location_query.address == "Москва, Домашняя 1"
    request_file.write_text(json.dumps({"week_key": "2026-W50", "seed": 19}), encoding="utf-8")
    rejected = runner.invoke(app, [
        "profile", "request", "--file", str(request_file), "--expected-version", "1",
    ])
    assert rejected.exit_code != 0
    with session_scope(session_factory) as session:
        assert ProfileService(session).get_week_request("2026-W50")[0].seed == 17


@pytest.mark.parametrize("duration", [7, 31])
def test_cli_period_request_generation_and_last_day_replacement(
    tmp_path, monkeypatch, session_factory, duration,
):
    from app.db.session import session_scope
    from app.services.planner.service import PlannerService
    from app.services.profile.service import ProfileService
    from app.services.recipes.service import CatalogService
    from tests.factories import make_recipe
    from tests.test_periods import seed_period_catalog

    monkeypatch.setattr("app.commands.plan._factory", lambda: session_factory)
    with session_scope(session_factory) as session:
        seed_period_catalog(session)
    runner = CliRunner()
    created = runner.invoke(app, [
        "profile", "week", "--start-date", "2026-12-29", "--duration-days", str(duration),
    ])
    assert created.exit_code == 0, created.output
    key = f"2026-12-29-P{duration}"
    generated = runner.invoke(app, ["plan", "generate", "--week", key, "--save"])
    assert generated.exit_code == 0 and "сохранён и принят" in generated.output, generated.output
    with session_scope(session_factory) as session:
        original = PlannerService(session).get_active_plan(key)
        replacement = CatalogService(session).add_recipe(make_recipe(
            id=100, title="Замена через CLI", kcal_per_portion="450",
        ))
        request = ProfileService(session).get_week_request(key)[0]
        assert request.duration_days == duration and request.start_date.isoformat() == "2026-12-29"
    portions = tmp_path / "portions.json"
    portions.write_text(json.dumps({"m1": "1.25", "m2": "1.25"}), encoding="utf-8")
    replaced = runner.invoke(app, [
        "plan", "replace", "--plan-id", "1", "--day", str(duration - 1), "--meal", "zavtrak",
        "--recipe-id", str(replacement.id), "--portions-file", str(portions), "--accept",
    ])
    assert replaced.exit_code == 0 and "Принята ревизия" in replaced.output, replaced.output
    shown = runner.invoke(app, ["plan", "show", "--week", key])
    assert shown.exit_code == 0 and f"{duration} дней" in shown.output
    with session_scope(session_factory) as session:
        plan = PlannerService(session).get_active_plan(key)
        assert len(plan.entries) == duration * 3
        assert plan.request_snapshot.start_date == original.request_snapshot.start_date
        assert next(entry for entry in plan.entries if entry.day == duration - 1
                    and entry.meal == "zavtrak").recipe_id == replacement.id
    request_file = tmp_path / "request.json"
    request_file.write_text(json.dumps({
        "start_date": "2027-03-15", "duration_days": duration, "seed": 17,
    }), encoding="utf-8")
    saved = runner.invoke(app, ["profile", "request", "--file", str(request_file)])
    assert saved.exit_code == 0, saved.output
    with session_scope(session_factory) as session:
        key = "2027-W11" if duration == 7 else "2027-03-15-P31"
        assert ProfileService(session).get_week_request(key)[0].seed == 17


def test_prices_reprice_cli_persists_preview_accepts_ready_and_refuses_without_premises(
    session_factory, monkeypatch, reprice_case,
):
    from sqlalchemy import select

    from app.db.models import PlanRow
    from app.services.contracts import MenuDraft, MenuPlan
    from app.services.prices.service import PricesService
    from app.services.profile.service import ProfileService
    from tests.factories import make_request

    monkeypatch.setattr("app.commands.prices._factory", lambda: session_factory)
    service, accepted_id = reprice_case
    session = service._session
    session.commit()
    original = service.get_document(accepted_id)
    old_json = session.get(PlanRow, accepted_id).snapshot_json
    # Реальные копейки: стартовая цена 9999 -> 29997 за 3 упаковки.
    assert original.basket_quote is not None
    assert original.basket_quote.total_kopecks == 29997
    PricesService(session).set_manual_price(1, "100", 10001, None)
    session.commit()

    runner = CliRunner()
    preview = runner.invoke(app, ["prices", "reprice", "--plan-id", str(accepted_id)])
    assert preview.exit_code == 0, preview.output
    assert "Статус: ready" in preview.output
    assert "Предпросмотр #" in preview.output and "активное меню не изменено" in preview.output
    preview_id = int(preview.output.split("Предпросмотр #")[1].split(";", 1)[0])
    # CLI писала в другой сессии: expire_all() не закрывает читающую транзакцию,
    # поэтому явно завершаем её и перечитываем БД с новым снимком.
    session.rollback()
    preview_document = service.get_document(preview_id)
    assert isinstance(preview_document, MenuDraft)
    assert preview_document.quote is not None and preview_document.quote.total_kopecks == 30003
    assert preview_document.entries == original.entries
    assert session.scalar(select(PlanRow.id).where(PlanRow.is_active == 1)) == accepted_id
    assert session.get(PlanRow, accepted_id).snapshot_json == old_json

    accepted = runner.invoke(app, ["prices", "reprice", "--plan-id", str(accepted_id), "--accept"])
    assert accepted.exit_code == 0, accepted.output
    assert "Принята новая ревизия #" in accepted.output
    # CLI писала в другой сессии: expire_all() не закрывает читающую транзакцию,
    # поэтому явно завершаем её и перечитываем БД с новым снимком.
    session.rollback()
    new_active_id = session.scalar(select(PlanRow.id).where(PlanRow.is_active == 1))
    assert new_active_id not in {accepted_id, preview_id}
    new_plan = service.get_document(new_active_id)
    assert isinstance(new_plan, MenuPlan)
    assert new_plan.basket_quote.total_kopecks == 30003
    assert new_plan.entries == original.entries
    assert new_plan.provenance.mode == "reprice"
    assert session.get(PlanRow, accepted_id).snapshot_json == old_json
    assert session.get(PlanRow, preview_id).state == "draft"
    new_json = session.get(PlanRow, new_active_id).snapshot_json

    # Неготовый over_limit-результат с --accept сохраняется только как предпросмотр.
    PricesService(session).set_manual_price(1, "100", 20000, None)
    session.commit()
    over = runner.invoke(app, ["prices", "reprice", "--plan-id", str(new_active_id), "--accept"])
    assert over.exit_code == 0, over.output
    assert "Статус: no_solution_found" in over.output
    assert "Предпросмотр #" in over.output and "Принята" not in over.output
    over_draft_id = int(over.output.split("Предпросмотр #")[1].split(";", 1)[0])
    session.rollback()
    over_draft = service.get_document(over_draft_id)
    assert isinstance(over_draft, MenuDraft)
    assert over_draft.quote is not None and over_draft.quote.total_kopecks == 60000
    assert session.scalar(select(PlanRow.id).where(PlanRow.is_active == 1)) == new_active_id
    assert session.get(PlanRow, new_active_id).snapshot_json == new_json

    # Отказ без бюджета и без магазина не меняет активное меню.
    for week_key, budget, message in (
        ("2026-W51", None, "бюджет"),
        ("2026-W52", 30000, "торговая точка"),
    ):
        premise_request = make_request(
            week_key=week_key, no_repeat_days=3, budget_kopecks=budget, store_id=None,
        )
        ProfileService(session).save_week_request(premise_request)
        premise_draft_id = service.save_draft(MenuDraft(request_snapshot=premise_request))
        session.commit()
        refused = runner.invoke(app, ["prices", "reprice", "--plan-id", str(premise_draft_id)])
        assert refused.exit_code != 0, refused.output
        assert isinstance(refused.exception, ValueError)
        assert message in str(refused.exception)
    session.rollback()
    assert session.scalar(select(PlanRow.id).where(PlanRow.is_active == 1)) == new_active_id
    assert service.get_document(accepted_id).model_dump_json() == old_json


def test_cli_replace_snack_by_meal_index(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, session_factory,
) -> None:
    from datetime import date

    from app.db.session import session_scope
    from app.services.contracts import Member, Tool
    from app.services.planner.quick import generate_quick_menu
    from app.services.planner.service import PlannerService
    from app.services.recipes.service import CatalogService
    from tests.factories import make_ingredient
    from tests.test_snacks import _catalog

    monkeypatch.setattr("app.commands.plan._factory", lambda: session_factory)
    with session_scope(session_factory) as session:
        catalog = CatalogService(session)
        for tool_id in ("stove", "pot"):
            catalog.add_tool(Tool(id=tool_id, name=tool_id, kind="appliance"))
        catalog.add_ingredient(make_ingredient(composition_reviewed=True))
        stored = [catalog.add_recipe(recipe) for recipe in _catalog(per_meal=4, snacks=5)]
        generation = generate_quick_menu(
            session, members=[Member(id="m1", label="Аня", kcal_target=Decimal(1800))],
            excluded_ingredient_ids=[], duration_days=7, start_date=date(2026, 12, 7),
            snacks_per_day=1,
        )
        assert generation.result.status == "ready", generation.result.reasons
        plan_id = generation.plan_id
        assert plan_id is not None
        plan = PlannerService(session).get_document(plan_id)
        week_key = plan.request_snapshot.week_key
        used_near = {entry.recipe_id for entry in plan.entries if entry.day < 4}
        replacement = next(
            recipe for recipe in stored
            if "perekus" in recipe.meals and recipe.id not in used_near
        )
    portions = tmp_path / "portions.json"
    portions.write_text(json.dumps({"m1": "1"}), encoding="utf-8")
    runner = CliRunner()
    replaced = runner.invoke(app, [
        "plan", "replace", "--plan-id", str(plan_id), "--day", "0",
        "--meal", "perekus", "--meal-index", "0", "--recipe-id", str(replacement.id),
        "--portions-file", str(portions), "--accept",
    ])
    assert replaced.exit_code == 0, replaced.output
    assert "Принята ревизия" in replaced.output
    with session_scope(session_factory) as session:
        active = PlannerService(session).get_active_plan(week_key)
        assert active is not None
        snack = next(
            entry for entry in active.entries
            if entry.day == 0 and entry.meal == "perekus" and entry.meal_index == 0
        )
        assert snack.recipe_id == replacement.id
