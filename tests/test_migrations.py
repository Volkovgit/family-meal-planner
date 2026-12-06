"""M0: миграции Alembic создают схему по 02-data-schemas."""
from __future__ import annotations

from pathlib import Path

import pytest
from alembic import command
from alembic.config import Config
from sqlalchemy import inspect

from app.db.session import make_engine

EXPECTED_TABLES = {
    "ingredients", "tools", "recipes", "stores", "ingredient_map",
    "price_observations", "family_profile", "week_requests", "plans",
    "shopping_checks", "jobs_log",
}


def test_migration_creates_schema(tmp_path: Path, monkeypatch):
    db_path = tmp_path / "m.db"
    cfg = Config("alembic.ini")
    cfg.set_main_option("sqlalchemy.url", f"sqlite:///{db_path}")
    command.upgrade(cfg, "head")

    engine = make_engine(db_path)
    tables = set(inspect(engine).get_table_names())
    engine.dispose()
    assert tables >= EXPECTED_TABLES


def test_migration_enforces_constraints(tmp_path: Path):
    import sqlite3

    db_path = tmp_path / "m.db"
    cfg = Config("alembic.ini")
    cfg.set_main_option("sqlalchemy.url", f"sqlite:///{db_path}")
    command.upgrade(cfg, "head")

    conn = sqlite3.connect(db_path)
    conn.execute("PRAGMA foreign_keys=ON")
    # status вне списка запрещён
    try:
        conn.execute(
            "INSERT INTO recipes (source, source_id, revision, status, document_json)"
            " VALUES ('t','1',1,'bogus','{}')"
        )
        raise AssertionError("CHECK(status) не сработал")
    except sqlite3.IntegrityError:
        pass
    # активный план только accepted
    conn.execute(
        "INSERT INTO week_requests (week_key, version, document_json, updated_at)"
        " VALUES ('2026-W50', 1, '{}', '2026-12-01T00:00:00+03:00')"
    )
    try:
        conn.execute(
            "INSERT INTO plans (week_request_id, request_version, revision, state,"
            " is_active, snapshot_json, created_at)"
            " VALUES (1, 1, 1, 'draft', 1, '{}', '2026-12-01T00:00:00+03:00')"
        )
        raise AssertionError("CHECK(is_active -> accepted) не сработал")
    except sqlite3.IntegrityError:
        pass
    conn.close()


def test_existing_database_is_backed_up_before_upgrade(tmp_path: Path):
    import sqlite3
    from contextlib import closing

    db_path = tmp_path / "existing.db"
    with closing(sqlite3.connect(db_path)) as connection:
        connection.execute("CREATE TABLE preserved(value TEXT)")
        connection.execute("INSERT INTO preserved VALUES ('before migration')")
        connection.commit()
    cfg = Config("alembic.ini")
    cfg.set_main_option("sqlalchemy.url", f"sqlite:///{db_path}")
    cfg.attributes["backup_dir"] = tmp_path / "backups"
    command.upgrade(cfg, "head")
    copies = list((tmp_path / "backups").glob("mp-backup-*.db"))
    assert len(copies) == 1
    with closing(sqlite3.connect(copies[0])) as connection:
        assert connection.execute("SELECT value FROM preserved").fetchone()[0] == "before migration"
        assert connection.execute(
            "SELECT name FROM sqlite_master WHERE name='recipes'"
        ).fetchone() is None


def test_cooking_limit_removal_preserves_saved_household_and_plan_snapshots(tmp_path: Path):
    import json
    import sqlite3
    from contextlib import closing

    from app.services.contracts import FamilyProfile, MenuDraft, MenuPlan, MenuRequest
    from tests.factories import make_plan, make_request

    db_path = tmp_path / "legacy.db"
    cfg = Config("alembic.ini")
    cfg.set_main_option("sqlalchemy.url", f"sqlite:///{db_path}")
    cfg.attributes["backup_dir"] = tmp_path / "backups"
    command.upgrade(cfg, "26310eb35f1a")
    request = make_request()
    profile = FamilyProfile(members=request.members, restrictions_answered=True, tools_answered=True)
    accepted = make_plan(request)
    draft = MenuDraft(
        request_snapshot=request, entries=accepted.entries[:3],
        recipe_snapshots=accepted.recipe_snapshots, price_snapshot=accepted.price_snapshot,
        quote=accepted.basket_quote, issues=["Часть вариантов не подходит по времени готовки."],
        validation=accepted.validation, provenance=accepted.provenance,
    )
    retired = {
        "max_total_min_per_cook": {"weekday": 45, "weekend": 90},
        "max_active_min_per_day": {"weekday": 60, "weekend": 120},
    }
    profile_json = {**profile.model_dump(mode="json"), **retired}
    request_json = {**request.model_dump(mode="json"), **retired}
    snapshots = [accepted.model_dump(mode="json"), draft.model_dump(mode="json")]
    for snapshot in snapshots:
        snapshot["request_snapshot"].update(retired)
    with closing(sqlite3.connect(db_path)) as connection:
        connection.execute(
            "INSERT INTO family_profile VALUES (?, ?, ?, ?)",
            (1, 4, json.dumps(profile_json), "2026-12-01T00:00:00+00:00"),
        )
        connection.execute(
            "INSERT INTO week_requests (id, week_key, version, document_json, updated_at)"
            " VALUES (?, ?, ?, ?, ?)",
            (1, request.week_key, 3, json.dumps(request_json), "2026-12-01T00:00:00+00:00"),
        )
        for plan_id, state, active, snapshot in (
            (1, "accepted", 1, snapshots[0]), (2, "draft", 0, snapshots[1]),
        ):
            connection.execute(
                "INSERT INTO plans (id, week_request_id, request_version, revision, state,"
                " is_active, snapshot_json, created_at) VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
                (plan_id, 1, 3, plan_id, state, active, json.dumps(snapshot),
                 "2026-12-01T00:00:00+00:00"),
            )
        connection.commit()

    command.upgrade(cfg, "head")
    with closing(sqlite3.connect(db_path)) as connection:
        stored_profile, profile_version = connection.execute(
            "SELECT document_json, version FROM family_profile WHERE id = 1",
        ).fetchone()
        stored_request, request_version = connection.execute(
            "SELECT document_json, version FROM week_requests WHERE id = 1",
        ).fetchone()
        stored_plans = connection.execute(
            "SELECT snapshot_json, state, is_active, request_version, revision FROM plans ORDER BY id",
        ).fetchall()
    assert FamilyProfile.model_validate_json(stored_profile) == profile
    assert MenuRequest.model_validate_json(stored_request) == request
    assert (profile_version, request_version) == (4, 3)
    restored_plan = MenuPlan.model_validate_json(stored_plans[0][0])
    assert restored_plan == accepted
    restored_draft = MenuDraft.model_validate_json(stored_plans[1][0])
    assert restored_draft.request_snapshot == request
    assert restored_draft.entries == draft.entries
    assert restored_draft.quote == draft.quote
    assert restored_draft.price_snapshot == draft.price_snapshot
    assert restored_draft.provenance == draft.provenance
    assert restored_draft.issues == [] and restored_draft.validation is None
    assert [row[1:] for row in stored_plans] == [("accepted", 1, 3, 1), ("draft", 0, 3, 2)]
    backups = list((tmp_path / "backups").glob("mp-backup-*.db"))
    assert len(backups) == 1
    with closing(sqlite3.connect(backups[0])) as connection:
        old_profile = json.loads(connection.execute(
            "SELECT document_json FROM family_profile WHERE id = 1",
        ).fetchone()[0])
        assert old_profile["max_total_min_per_cook"] == retired["max_total_min_per_cook"]
        assert old_profile["max_active_min_per_day"] == retired["max_active_min_per_day"]
    command.upgrade(cfg, "head")
    assert list((tmp_path / "backups").glob("mp-backup-*.db")) == backups


@pytest.mark.parametrize("version", [1, 2])
def test_period_migration_backs_up_restores_and_reads_legacy_accepted_menu(tmp_path: Path, version: int):
    import json
    import sqlite3
    from contextlib import closing

    from app.db.backup import restore_db
    from app.db.session import make_session_factory, session_scope
    from app.services.contracts import FamilyProfile, MenuRequest
    from app.services.planner.service import PlannerService
    from app.services.report import render_html
    from tests.factories import make_plan, make_request

    db_path = tmp_path / "period-migration.db"
    cfg = Config("alembic.ini")
    cfg.set_main_option("sqlalchemy.url", f"sqlite:///{db_path}")
    cfg.attributes["backup_dir"] = tmp_path / "backups"
    command.upgrade(cfg, "4ce821fa9b71")
    request = make_request(week_key="2020-W01")
    plan = make_plan(request)
    legacy_request = request.model_dump(mode="json")
    legacy_request.pop("start_date")
    legacy_request.pop("duration_days")
    legacy_request["schema_version"] = version
    legacy_plan = plan.model_dump(mode="json")
    legacy_plan["request_snapshot"] = legacy_request
    legacy_plan["schema_version"] = version
    legacy_plan.pop("shopping_list")
    original_request = json.dumps(legacy_request, ensure_ascii=False)
    original_plan = json.dumps(legacy_plan, ensure_ascii=False)
    profile_json = FamilyProfile(members=request.members).model_dump_json()
    recipe = plan.recipe_snapshots[0].recipe
    with closing(sqlite3.connect(db_path)) as connection:
        connection.execute("INSERT INTO family_profile VALUES (1, 4, ?, ?)", (profile_json, "2026-12-01"))
        connection.execute(
            "INSERT INTO recipes VALUES (?, ?, ?, ?, ?, ?)",
            (recipe.id, recipe.source.name, recipe.source.source_id, recipe.revision,
             recipe.status, recipe.model_dump_json()),
        )
        connection.execute(
            "INSERT INTO week_requests VALUES (1, ?, 3, ?, ?)",
            (request.week_key, original_request, "2026-12-01"),
        )
        connection.execute(
            "INSERT INTO plans VALUES (1, 1, 3, 1, 'accepted', 1, ?, ?)",
            (original_plan, "2026-12-01"),
        )
        connection.commit()
    command.upgrade(cfg, "head")
    copies = list((tmp_path / "backups").glob("mp-backup-*.db"))
    assert len(copies) == 1
    with closing(sqlite3.connect(db_path)) as connection:
        migrated_json, request_version = connection.execute(
            "SELECT document_json, version FROM week_requests",
        ).fetchone()
        assert request_version == 3
        migrated = MenuRequest.model_validate_json(migrated_json)
        assert migrated.schema_version == 3
        assert migrated.start_date.isoformat() == "2019-12-30"
        assert migrated.end_date.isoformat() == "2020-01-05"
        assert migrated.duration_days == 7
        assert connection.execute("SELECT snapshot_json FROM plans").fetchone()[0] == original_plan
        assert connection.execute("SELECT document_json FROM family_profile").fetchone()[0] == profile_json
        assert connection.execute("SELECT document_json FROM recipes").fetchone()[0] == (
            recipe.model_dump_json()
        )
    engine = make_engine(db_path)
    try:
        with session_scope(make_session_factory(engine)) as session:
            planner = PlannerService(session)
            restored = planner.get_active_plan(request.week_key)
            assert restored is not None
            assert restored.request_snapshot.start_date.isoformat() == "2019-12-30"
            assert len(restored.entries) == 21
            html = render_html(restored)
            assert "30.12.2019" in html and "05.01.2020" in html
    finally:
        engine.dispose()
    isolated = tmp_path / "restored.db"
    restore_db(copies[0], isolated, tmp_path / "restore-safety")
    with closing(sqlite3.connect(isolated)) as connection:
        assert connection.execute("PRAGMA integrity_check").fetchone()[0] == "ok"
        assert connection.execute("SELECT version_num FROM alembic_version").fetchone()[0] == "4ce821fa9b71"
        assert connection.execute("SELECT document_json FROM week_requests").fetchone()[0] == original_request
        assert connection.execute("SELECT snapshot_json FROM plans").fetchone()[0] == original_plan
        assert connection.execute("SELECT document_json FROM family_profile").fetchone()[0] == profile_json
        assert connection.execute("SELECT document_json FROM recipes").fetchone()[0] == (
            recipe.model_dump_json()
        )
    command.upgrade(cfg, "head")
    assert list((tmp_path / "backups").glob("mp-backup-*.db")) == copies
