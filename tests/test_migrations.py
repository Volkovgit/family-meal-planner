"""M0: миграции Alembic создают схему по 02-data-schemas."""
from __future__ import annotations

import json
import sqlite3
from contextlib import closing
from pathlib import Path

import pytest
from alembic import command
from alembic.config import Config
from sqlalchemy import inspect

from app.db.session import make_engine

EXPECTED_TABLES = {
    "ingredients", "tools", "recipes", "stores", "ingredient_map",
    "price_observations", "family_profile", "week_requests", "plans",
    "shopping_checks", "jobs_log", "recipe_usage", "recipe_feedback",
    "recipe_reports", "cooked_marks",
}

PRE_PERIOD_REVISION = "4ce821fa9b71"
PRE_FEEDBACK_SCOPE_REVISION = "a9c1e2f3b4d5"
HEAD_REVISION = "e3f4a5b6c7d8"
UNCHANGED_TABLES = (
    "ingredients", "tools", "recipes", "stores", "ingredient_map", "price_observations",
    "family_profile", "plans", "shopping_checks", "jobs_log",
)


def _table_rows(connection: sqlite3.Connection) -> dict[str, list[tuple]]:
    """Полное содержимое таблиц вне week_requests: миграция периодов их не меняет."""
    return {
        table: connection.execute(f"SELECT * FROM {table} ORDER BY rowid").fetchall()
        for table in UNCHANGED_TABLES
    }


def _request_rows(connection: sqlite3.Connection) -> list[tuple]:
    """Метаданные строк анкеты (id/ключ/version/updated_at): журнал изменений не теряется."""
    return connection.execute(
        "SELECT id, week_key, version, updated_at FROM week_requests ORDER BY id",
    ).fetchall()


def _request_documents(connection: sqlite3.Connection) -> dict[int, str]:
    return dict(connection.execute("SELECT id, document_json FROM week_requests"))


def _legacy_request(document: dict, version: int) -> dict:
    payload = json.loads(json.dumps(document, ensure_ascii=False))
    payload.pop("start_date", None)
    payload.pop("duration_days", None)
    payload["schema_version"] = version
    return payload


def _legacy_menu(document: dict, version: int) -> dict:
    payload = json.loads(json.dumps(document, ensure_ascii=False))
    payload["request_snapshot"] = _legacy_request(payload["request_snapshot"], version)
    payload["schema_version"] = version
    payload.pop("shopping_list", None)
    return payload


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


def _seed_feedback(db_path: Path, rows: list[tuple[str, int, str]]) -> None:
    with closing(sqlite3.connect(db_path)) as connection:
        connection.execute("PRAGMA foreign_keys=ON")
        connection.execute(
            "INSERT INTO recipes (id, source, source_id, revision, status, document_json)"
            " VALUES (1, 'test', '1', 1, 'approved', '{}')"
        )
        connection.executemany(
            "INSERT INTO recipe_feedback (session_id, recipe_id, verdict, updated_at)"
            " VALUES (?, 1, ?, '2026-12-01T00:00:00+00:00')",
            rows,
        )
        connection.commit()


def test_feedback_scope_migration_backfills_any_and_keeps_index(tmp_path: Path):
    db_path = tmp_path / "feedback-scope.db"
    cfg = Config("alembic.ini")
    cfg.set_main_option("sqlalchemy.url", f"sqlite:///{db_path}")
    command.upgrade(cfg, PRE_FEEDBACK_SCOPE_REVISION)
    _seed_feedback(db_path, [("session-a", "like")])

    command.upgrade(cfg, "head")

    with closing(sqlite3.connect(db_path)) as connection:
        columns = {
            row[1]: row for row in connection.execute(
                "PRAGMA table_info(recipe_feedback)"
            ).fetchall()
        }
        assert columns["meal_slot"][3] == 1  # NOT NULL
        assert columns["meal_slot"][4] == "'any'"
        assert columns["meal_slot"][5] == 3  # третий компонент составного PK
        rows = connection.execute(
            "SELECT session_id, recipe_id, meal_slot, verdict FROM recipe_feedback"
        ).fetchall()
        assert rows == [("session-a", 1, "any", "like")]
        indexes = {
            row[0] for row in connection.execute(
                "SELECT name FROM sqlite_master WHERE type='index' AND tbl_name='recipe_feedback'"
            )
        }
        assert "idx_feedback_recipe" in indexes
        foreign_keys = connection.execute(
            "PRAGMA foreign_key_list(recipe_feedback)"
        ).fetchall()
        assert {(row[2], row[3]) for row in foreign_keys} == {("recipes", "recipe_id")}
        try:
            connection.execute(
                "INSERT INTO recipe_feedback"
                " (session_id, recipe_id, meal_slot, verdict, updated_at)"
                " VALUES ('session-b', 1, 'brunch', 'like', '2026-12-01')"
            )
            raise AssertionError("CHECK(meal_slot) не сработал")
        except sqlite3.IntegrityError:
            pass


def test_feedback_scope_downgrade_requires_restore_for_scoped_rows(tmp_path: Path):
    db_path = tmp_path / "feedback-scope-downgrade.db"
    cfg = Config("alembic.ini")
    cfg.set_main_option("sqlalchemy.url", f"sqlite:///{db_path}")
    cfg.attributes["backup_dir"] = tmp_path / "backups"
    command.upgrade(cfg, "head")
    _seed_feedback(db_path, [("session-a", "like")])
    with closing(sqlite3.connect(db_path)) as connection:
        connection.execute(
            "INSERT INTO recipe_feedback"
            " (session_id, recipe_id, meal_slot, verdict, updated_at)"
            " VALUES ('session-a', 1, 'obed', 'dislike', '2026-12-01')"
        )
        connection.commit()

    with pytest.raises(RuntimeError, match="восстановите резервную копию"):
        command.downgrade(cfg, PRE_FEEDBACK_SCOPE_REVISION)

    with closing(sqlite3.connect(db_path)) as connection:
        # Откат останавливается на ревизии meal_slot (b7e4c9d1a2f3): более новые
        # ревизии этой ветки (reports/cooked_marks) к моменту ошибки уже откатаны.
        assert connection.execute("SELECT version_num FROM alembic_version").fetchone()[0] == (
            "b7e4c9d1a2f3"
        )
        assert connection.execute(
            "SELECT COUNT(*) FROM recipe_feedback WHERE meal_slot <> 'any'"
        ).fetchone()[0] == 1


def test_feedback_scope_downgrade_keeps_any_rows(tmp_path: Path):
    db_path = tmp_path / "feedback-scope-reversible.db"
    cfg = Config("alembic.ini")
    cfg.set_main_option("sqlalchemy.url", f"sqlite:///{db_path}")
    cfg.attributes["backup_dir"] = tmp_path / "backups"
    command.upgrade(cfg, "head")
    _seed_feedback(db_path, [("session-a", "dislike")])

    command.downgrade(cfg, PRE_FEEDBACK_SCOPE_REVISION)

    with closing(sqlite3.connect(db_path)) as connection:
        assert connection.execute("SELECT version_num FROM alembic_version").fetchone()[0] == (
            PRE_FEEDBACK_SCOPE_REVISION
        )
        columns = {
            row[1] for row in connection.execute(
                "PRAGMA table_info(recipe_feedback)"
            ).fetchall()
        }
        assert "meal_slot" not in columns
        assert connection.execute(
            "SELECT session_id, recipe_id, verdict FROM recipe_feedback"
        ).fetchall() == [("session-a", 1, "dislike")]
        assert connection.execute(
            "SELECT name FROM sqlite_master WHERE type='index' AND name='idx_feedback_recipe'"
        ).fetchone() is not None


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


def test_recipe_reports_migration_backs_up_and_keeps_feedback(tmp_path: Path):
    """P2-12: миграция жалоб на состав создаёт таблицу, сохраняет оценки и делает бэкап."""
    from app.db.models import RecipeReportRow

    db_path = tmp_path / "reports.db"
    cfg = Config("alembic.ini")
    cfg.set_main_option("sqlalchemy.url", f"sqlite:///{db_path}")
    cfg.attributes["backup_dir"] = tmp_path / "backups"
    command.upgrade(cfg, "c1a2b3d4e5f6")
    with closing(sqlite3.connect(db_path)) as connection:
        connection.execute("PRAGMA foreign_keys=ON")
        connection.execute(
            "INSERT INTO recipes (id, source, source_id, revision, status, document_json)"
            " VALUES (1, 'manual', 'r1', 1, 'approved', ?)",
            (json.dumps({"title_ru": "Каша"}, ensure_ascii=False),),
        )
        connection.execute(
            "INSERT INTO recipe_feedback (session_id, recipe_id, verdict, updated_at)"
            " VALUES ('session-a', 1, 'like', '2026-12-01T00:00:00+00:00')"
        )
        connection.commit()

    command.upgrade(cfg, "head")
    copies = list((tmp_path / "backups").glob("mp-backup-*.db"))
    assert len(copies) == 1
    with closing(sqlite3.connect(copies[0])) as connection:
        assert connection.execute(
            "SELECT name FROM sqlite_master WHERE name='recipe_reports'",
        ).fetchone() is None
        assert connection.execute(
            "SELECT verdict FROM recipe_feedback",
        ).fetchone() == ("like",)

    with closing(sqlite3.connect(db_path)) as connection:
        connection.execute("PRAGMA foreign_keys=ON")
        assert connection.execute(
            "SELECT version_num FROM alembic_version",
        ).fetchone()[0] == HEAD_REVISION
        assert connection.execute(
            "SELECT name FROM sqlite_master WHERE type='table' AND name='recipe_reports'",
        ).fetchone() is not None
        assert connection.execute(
            "SELECT verdict FROM recipe_feedback",
        ).fetchone() == ("like",)
        # Ограничение статуса и внешний ключ на рецепт работают.
        try:
            connection.execute(
                "INSERT INTO recipe_reports (recipe_id, session_id, status, created_at,"
                " document_json) VALUES (1, 'session-a', 'bogus', '2026-12-01T00:00:00+00:00', '{}')"
            )
            raise AssertionError("CHECK(status) не сработал")
        except sqlite3.IntegrityError:
            pass
        try:
            connection.execute(
                "INSERT INTO recipe_reports (recipe_id, session_id, status, created_at,"
                " document_json) VALUES (999, 'session-a', 'new', '2026-12-01T00:00:00+00:00', '{}')"
            )
            raise AssertionError("FK(recipe_id) не сработал")
        except sqlite3.IntegrityError:
            pass
        connection.execute(
            "INSERT INTO recipe_reports (recipe_id, session_id, status, created_at, document_json)"
            " VALUES (1, 'session-a', 'new', '2026-12-01T00:00:00+00:00', ?)",
            (json.dumps({"schema_version": 1, "text": "В составе есть молоко"},
                        ensure_ascii=False),),
        )
        connection.commit()
        assert connection.execute(
            "SELECT recipe_id, status FROM recipe_reports",
        ).fetchall() == [(1, "new")]
        assert connection.execute("PRAGMA integrity_check").fetchone()[0] == "ok"

    # Модель читает миграционную таблицу той же формой, что ждёт сервис.
    engine = make_engine(db_path)
    try:
        from sqlalchemy.orm import Session

        from app.services.feedback import FeedbackService

        with Session(engine) as session:
            reports = FeedbackService(session).list_reports()
            assert [(item.recipe_id, item.text) for item in reports] == [
                (1, "В составе есть молоко"),
            ]
            assert isinstance(session.query(RecipeReportRow).first(), RecipeReportRow)
    finally:
        engine.dispose()

    # Повторный upgrade head не создаёт лишнюю копию.
    command.upgrade(cfg, "head")
    assert list((tmp_path / "backups").glob("mp-backup-*.db")) == copies


def test_cooked_marks_migration_backs_up_and_keeps_plans(tmp_path: Path):
    """P2-08: миграция отметок «приготовлено» создаёт таблицу, хранит план и делает бэкап."""
    from app.db.models import CookedMarkRow

    db_path = tmp_path / "cooked.db"
    cfg = Config("alembic.ini")
    cfg.set_main_option("sqlalchemy.url", f"sqlite:///{db_path}")
    cfg.attributes["backup_dir"] = tmp_path / "backups"
    command.upgrade(cfg, "d2e3f4a5b6c7")
    snapshot = json.dumps({
        "kind": "plan", "week_key": "2026-W50", "revision": 1,
        "entries": [], "request_snapshot": {}, "validation": {"ok": True},
        "provenance": {
            "algorithm_version": "1", "seed": 42, "input_hash": "x",
        },
        "created_at": "2026-12-01T00:00:00+00:00",
    })
    with closing(sqlite3.connect(db_path)) as connection:
        connection.execute("PRAGMA foreign_keys=ON")
        connection.execute(
            "INSERT INTO week_requests (id, week_key, version, document_json, updated_at)"
            " VALUES (1, '2026-W50', 1, '{}', '2026-12-01T00:00:00+00:00')"
        )
        connection.execute(
            "INSERT INTO plans (id, week_request_id, request_version, revision, state,"
            " is_active, snapshot_json, created_at)"
            " VALUES (1, 1, 1, 1, 'accepted', 1, ?, '2026-12-01T00:00:00+00:00')",
            (snapshot,),
        )
        connection.commit()

    command.upgrade(cfg, "head")
    copies = list((tmp_path / "backups").glob("mp-backup-*.db"))
    assert len(copies) == 1
    with closing(sqlite3.connect(copies[0])) as connection:
        assert connection.execute(
            "SELECT name FROM sqlite_master WHERE name='cooked_marks'",
        ).fetchone() is None
        assert connection.execute("SELECT snapshot_json FROM plans WHERE id = 1").fetchone()[0] == snapshot

    with closing(sqlite3.connect(db_path)) as connection:
        connection.execute("PRAGMA foreign_keys=ON")
        assert connection.execute("SELECT version_num FROM alembic_version").fetchone()[0] == HEAD_REVISION
        assert connection.execute(
            "SELECT name FROM sqlite_master WHERE type='table' AND name='cooked_marks'",
        ).fetchone() is not None
        assert connection.execute("SELECT snapshot_json FROM plans WHERE id = 1").fetchone()[0] == snapshot
        document = json.dumps({"schema_version": 1, "slot_label": "Завтрак"}, ensure_ascii=False)
        connection.execute(
            "INSERT INTO cooked_marks (plan_id, day, meal, slot_index, session_id,"
            " cooked_at, document_json) VALUES (1, 0, 'zavtrak', 0, 'session-a',"
            " '2026-12-01T00:00:00+00:00', ?)",
            (document,),
        )
        # Повтор той же отметки той же сессией запрещён уникальностью.
        try:
            connection.execute(
                "INSERT INTO cooked_marks (plan_id, day, meal, slot_index, session_id,"
                " cooked_at, document_json) VALUES (1, 0, 'zavtrak', 0, 'session-a',"
                " '2026-12-01T00:00:00+00:00', ?)",
                (document,),
            )
            raise AssertionError("UNIQUE(plan_id, day, meal, slot_index, session_id) не сработал")
        except sqlite3.IntegrityError:
            pass
        # Неизвестный приём пищи и внешний ключ на план проверяются.
        for sql in (
            "INSERT INTO cooked_marks (plan_id, day, meal, slot_index, session_id,"
            " cooked_at, document_json) VALUES (1, 0, 'bogus', 0, 'session-b',"
            " '2026-12-01T00:00:00+00:00', '{}')",
            "INSERT INTO cooked_marks (plan_id, day, meal, slot_index, session_id,"
            " cooked_at, document_json) VALUES (999, 0, 'obed', 0, 'session-b',"
            " '2026-12-01T00:00:00+00:00', '{}')",
        ):
            try:
                connection.execute(sql)
                raise AssertionError(f"ограничение не сработало: {sql}")
            except sqlite3.IntegrityError:
                pass
        connection.commit()
        assert connection.execute(
            "SELECT plan_id, day, meal, slot_index FROM cooked_marks",
        ).fetchall() == [(1, 0, "zavtrak", 0)]
        assert connection.execute("PRAGMA integrity_check").fetchone()[0] == "ok"

    engine = make_engine(db_path)
    try:
        from sqlalchemy.orm import Session

        from app.errors import BadInputError

        with Session(engine) as session:
            row = session.query(CookedMarkRow).first()
            assert row is not None
            assert json.loads(row.document_json)["slot_label"] == "Завтрак"
            # Кривой документ плана не читается как MenuPlan — отметка не должна
            # проходить дальше валидации плана (BadInputError, не падение).
            from app.services.cooking import CookingService

            try:
                CookingService(session).set_cooked(1, 0, "zavtrak", 0, "session-c")
                raise AssertionError("ожидалась BadInputError для нечитаемого плана")
            except BadInputError:
                pass
    finally:
        engine.dispose()

    # Повторный upgrade head не создаёт лишнюю копию.
    command.upgrade(cfg, "head")
    assert list((tmp_path / "backups").glob("mp-backup-*.db")) == copies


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


def test_period_migration_downgrade_requires_restore_and_keeps_month_requests(tmp_path: Path):
    """downgrade() не обрезает месячные меню и явно требует restore, а не потери данных."""
    db_path = tmp_path / "period-downgrade.db"
    cfg = Config("alembic.ini")
    cfg.set_main_option("sqlalchemy.url", f"sqlite:///{db_path}")
    cfg.attributes["backup_dir"] = tmp_path / "backups"
    command.upgrade(cfg, "head")
    month_request = {
        "schema_version": 3,
        "week_key": "2026-12-01-P31",
        "start_date": "2026-12-01",
        "duration_days": 31,
        "shopping_date": "2026-12-01",
        "members": [{"id": "m1", "label": "Аня", "kcal_target": "1800"}],
        "restrictions_answered": True,
        "tools_answered": True,
    }
    legacy_request = {
        "schema_version": 1,
        "week_key": "2020-W01",
        "shopping_date": "2019-12-28",
        "members": [{"id": "m1", "label": "Аня", "kcal_target": "1800"}],
    }
    with closing(sqlite3.connect(db_path)) as connection:
        connection.execute(
            "INSERT INTO week_requests (week_key, version, document_json, updated_at)"
            " VALUES (?, 1, ?, ?)",
            (month_request["week_key"], json.dumps(month_request, ensure_ascii=False), "2026-12-01"),
        )
        connection.execute(
            "INSERT INTO week_requests (week_key, version, document_json, updated_at)"
            " VALUES (?, 1, ?, ?)",
            (legacy_request["week_key"], json.dumps(legacy_request, ensure_ascii=False), "2026-12-01"),
        )
        connection.commit()
    with pytest.raises(RuntimeError, match="восстановите резервную копию"):
        command.downgrade(cfg, PRE_PERIOD_REVISION)
    # Отказ не тронул данные: месячная анкета и её длительность целы.
    # Откат 8b1f4c2d7a90→71d3b6a849c2 обратим и проходит; падает следующий шаг,
    # поэтому «текущая» ревизия здесь — 71d3b6a849c2, а не HEAD.
    with closing(sqlite3.connect(db_path)) as connection:
        assert connection.execute("SELECT version_num FROM alembic_version").fetchone()[0] == (
            "71d3b6a849c2"
        )
        rows = dict(connection.execute(
            "SELECT week_key, document_json FROM week_requests",
        ).fetchall())
    assert json.loads(rows["2026-12-01-P31"])["duration_days"] == 31
    assert json.loads(rows["2020-W01"])["schema_version"] == 1


def _seed_legacy_database(db_path: Path, version: int) -> dict[str, str]:
    """Наполняет базу до ревизии 4ce821fa9b71 полной историей и ценами.

    Возвращает записанные документы (исходные строки JSON), чтобы сравнивать
    их с содержимым после upgrade и настоящего restore.
    """
    from datetime import date

    from app.services.contracts import (
        FamilyProfile,
        ManualOverride,
        MenuDraft,
        Tool,
    )
    from tests.factories import make_ingredient, make_observation, make_plan, make_request, make_store

    request = make_request(week_key="2020-W01")
    plan = make_plan(request)
    legacy_request = _legacy_request(request.model_dump(mode="json"), version)

    def _plan_doc(revision: int, marker: str) -> dict:
        document = _legacy_menu(plan.model_dump(mode="json"), version)
        document["revision"] = revision
        document["provenance"]["input_hash"] = marker
        return document

    superseded_doc = _plan_doc(1, "superseded-snapshot")
    accepted_doc = _plan_doc(2, "active-snapshot")
    draft_doc = _legacy_menu(MenuDraft(
        request_snapshot=request,
        entries=plan.entries[:3],
        recipe_snapshots=plan.recipe_snapshots,
        price_snapshot=plan.price_snapshot,
        quote=plan.basket_quote,
        provenance=plan.provenance,
    ).model_dump(mode="json"), version)

    profile = FamilyProfile(
        members=request.members,
        restrictions_answered=True,
        tools_answered=True,
        available_tool_ids=["stove", "pot"],
        store_id=1,
        no_repeat_days=3,
    )
    profile_json = profile.model_dump_json()
    stored_recipe = plan.recipe_snapshots[0].recipe.model_copy(update={
        "description": "Проверено вручную",
        "manual_overrides": [ManualOverride(
            field="portion_weight_g", basis="кухонные весы", date=date(2026, 11, 30),
        )],
    })
    review_recipe = stored_recipe.model_copy(update={
        "id": 2,
        "title_ru": "Салат на проверке",
        "status": "needs_review",
        "source": stored_recipe.source.model_copy(update={"source_id": "m2"}),
        "issues": ["состав требует проверки"],
    })
    ingredient_rows = [
        (1, "Овсянка", make_ingredient(id=1).model_dump_json()),
        (2, "Молоко", make_ingredient(id=2, name="Молоко", unit="ml").model_dump_json()),
    ]
    tool_rows = [
        ("stove", "Плита", Tool(id="stove", name="Плита", kind="appliance").model_dump_json()),
        ("pot", "Кастрюля", Tool(id="pot", name="Кастрюля", kind="utensil").model_dump_json()),
    ]
    store_json = make_store(1).model_dump_json()
    observation = make_observation(store_id=1, sku="100", price_kopecks=9999)
    observation_json = observation.model_dump_json()
    documents = {
        "request": json.dumps(legacy_request, ensure_ascii=False),
        "superseded": json.dumps(superseded_doc, ensure_ascii=False),
        "accepted": json.dumps(accepted_doc, ensure_ascii=False),
        "draft": json.dumps(draft_doc, ensure_ascii=False),
    }
    with closing(sqlite3.connect(db_path)) as connection:
        connection.execute("PRAGMA foreign_keys=ON")
        connection.execute("INSERT INTO family_profile VALUES (1, 4, ?, ?)",
                           (profile_json, "2026-12-01T00:00:00+00:00"))
        for ingredient_id, name, document in ingredient_rows:
            connection.execute("INSERT INTO ingredients VALUES (?, ?, ?)",
                               (ingredient_id, name, document))
        for tool_id, name, document in tool_rows:
            connection.execute("INSERT INTO tools VALUES (?, ?, ?)", (tool_id, name, document))
        for row in (
            (1, stored_recipe.source.name, stored_recipe.source.source_id, stored_recipe.revision,
             stored_recipe.status, stored_recipe.model_dump_json()),
            (2, review_recipe.source.name, review_recipe.source.source_id, review_recipe.revision,
             review_recipe.status, review_recipe.model_dump_json()),
        ):
            connection.execute(
                "INSERT INTO recipes (id, source, source_id, revision, status, document_json)"
                " VALUES (?, ?, ?, ?, ?, ?)",
                row,
            )
        connection.execute(
            "INSERT INTO stores VALUES (1, 'lenta', '1453', 'lo', ?)", (store_json,),
        )
        connection.execute(
            "INSERT INTO price_observations (id, store_id, sku, observed_at, price_kopecks,"
            " idempotency_key, document_json) VALUES (1, 1, ?, ?, ?, ?, ?)",
            ("100", observation.observed_at.isoformat(), observation.price_kopecks,
             observation.idempotency_key, observation_json),
        )
        connection.execute(
            "INSERT INTO ingredient_map VALUES (1, 1, '100', 'confirmed', ?)",
            (json.dumps({"note": "подтверждено вручную"}, ensure_ascii=False),),
        )
        connection.execute(
            "INSERT INTO week_requests VALUES (1, ?, 4, ?, ?)",
            (request.week_key, documents["request"], "2026-12-01T00:00:00+00:00"),
        )
        connection.execute(
            "INSERT INTO plans VALUES (1, 1, 4, 1, 'superseded', 0, ?, ?)",
            (documents["superseded"], "2026-11-24T00:00:00+00:00"),
        )
        connection.execute(
            "INSERT INTO plans VALUES (2, 1, 4, 2, 'accepted', 1, ?, ?)",
            (documents["accepted"], "2026-12-01T00:00:00+00:00"),
        )
        connection.execute(
            "INSERT INTO plans VALUES (3, 1, 4, 3, 'draft', 0, ?, ?)",
            (documents["draft"], "2026-12-02T00:00:00+00:00"),
        )
        connection.execute("INSERT INTO shopping_checks VALUES (2, 1, 1)")
        connection.execute("INSERT INTO shopping_checks VALUES (2, 2, 0)")
        connection.execute(
            "INSERT INTO jobs_log VALUES (1, 'weekly-price-refresh', 'ok', ?, ?, ?)",
            ("2026-12-01T00:00:00+00:00", "2026-12-01T00:01:00+00:00", json.dumps({"updated": 1})),
        )
        connection.commit()
    return documents


def _pre_migration_snapshot(path: Path) -> dict[str, object]:
    with closing(sqlite3.connect(path)) as connection:
        return {
            "tables": _table_rows(connection),
            "requests": _request_rows(connection),
            "request_docs": _request_documents(connection),
            "revision": connection.execute("SELECT version_num FROM alembic_version").fetchone()[0],
        }


@pytest.mark.parametrize("version", [1, 2])
def test_period_migration_backs_up_restores_and_reads_legacy_accepted_menu(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, version: int,
):
    from fastapi.testclient import TestClient

    import app.main as main
    from app.config import DEFAULTS, Settings
    from app.db.backup import restore_db
    from app.db.maintenance import application_lock
    from app.db.session import make_session_factory, session_scope
    from app.services.contracts import IngredientMapping, MenuRequest
    from app.services.planner.service import PlannerService
    from app.services.prices.service import PricesService
    from app.services.profile.service import ProfileService
    from app.services.recipes.service import CatalogService
    from app.services.report import render_html
    from app.web.routes import pages

    db_path = tmp_path / "period-migration.db"
    cfg = Config("alembic.ini")
    cfg.set_main_option("sqlalchemy.url", f"sqlite:///{db_path}")
    cfg.attributes["backup_dir"] = tmp_path / "backups"
    command.upgrade(cfg, PRE_PERIOD_REVISION)
    documents = _seed_legacy_database(db_path, version)
    before = _pre_migration_snapshot(db_path)
    assert before["revision"] == PRE_PERIOD_REVISION
    assert len(before["requests"]) == 1 and before["requests"][0][3] == "2026-12-01T00:00:00+00:00"
    # Preflight: до upgrade анкета ещё без start_date и в схеме 1/2, а история уже полная.
    legacy_request_doc = before["request_docs"][1]
    assert isinstance(legacy_request_doc, str)
    assert "start_date" not in json.loads(legacy_request_doc)
    assert json.loads(legacy_request_doc)["schema_version"] == version
    assert len(before["tables"]["plans"]) == 3

    # Upgrade: страховочная копия создаётся до изменения анкеты.
    command.upgrade(cfg, "head")
    copies = list((tmp_path / "backups").glob("mp-backup-*.db"))
    assert len(copies) == 1
    backup = _pre_migration_snapshot(copies[0])
    assert backup["revision"] == PRE_PERIOD_REVISION
    assert backup["tables"] == before["tables"]
    assert backup["requests"] == before["requests"]
    assert backup["request_docs"] == before["request_docs"]
    # Копия — именно предмиграционные документы: новое поле периода отсутствует.
    assert "start_date" not in json.loads(backup["request_docs"][1])

    # Миграция трогает только week_requests: строки, JSON и версии истории целы.
    with closing(sqlite3.connect(db_path)) as connection:
        after = {
            "tables": _table_rows(connection),
            "requests": _request_rows(connection),
        }
        migrated_json, request_version = connection.execute(
            "SELECT document_json, version FROM week_requests",
        ).fetchone()
        original_request = documents["request"]
        assert isinstance(original_request, str)
        migrated = json.loads(migrated_json)
        legacy = json.loads(original_request)
        assert migrated.pop("schema_version") == 3
        assert migrated.pop("start_date") == "2019-12-30"
        assert migrated.pop("duration_days") == 7
        assert legacy.pop("schema_version") == version
        assert migrated == legacy
        assert request_version == 4  # пользовательская version не сброшена новым форматом
        parsed = MenuRequest.model_validate_json(migrated_json)
        assert parsed.schema_version == 3
        assert parsed.start_date.isoformat() == "2019-12-30"
        assert parsed.end_date.isoformat() == "2020-01-05"
        assert parsed.duration_days == 7
        assert parsed.week_key == "2020-W01"
    assert after["tables"] == before["tables"]
    assert after["requests"] == before["requests"]
    plans = {row[0]: row for row in after["tables"]["plans"]}
    assert plans[1][4] == "superseded" and plans[1][5] == 0
    assert plans[2][4] == "accepted" and plans[2][5] == 1
    assert plans[3][4] == "draft" and plans[3][5] == 0
    assert plans[1][2] == plans[2][2] == plans[3][2] == 4  # request_version не сброшен
    assert plans[1][6] == documents["superseded"]
    assert plans[2][6] == documents["accepted"]
    assert plans[3][6] == documents["draft"]
    assert after["tables"]["shopping_checks"] == [(2, 1, 1), (2, 2, 0)]

    # Сервис читает старое принятое меню без записи и сохраняет прежние даты/котировку.
    engine = make_engine(db_path)
    try:
        with session_scope(make_session_factory(engine)) as session:
            planner = PlannerService(session)
            restored = planner.get_active_plan("2020-W01")
            assert restored is not None
            assert restored.request_snapshot.start_date.isoformat() == "2019-12-30"
            assert restored.request_snapshot.end_date.isoformat() == "2020-01-05"
            assert restored.revision == 2 and restored.provenance.input_hash == "active-snapshot"
            assert len(restored.entries) == 21
            assert restored.basket_quote is not None
            assert restored.basket_quote.total_kopecks == 39996
            assert restored.price_snapshot is not None and restored.price_snapshot.id == "snap1"
            html = render_html(restored)
            assert "30.12.2019" in html and "05.01.2020" in html
    finally:
        engine.dispose()
    with closing(sqlite3.connect(db_path)) as connection:
        assert connection.execute("SELECT version_num FROM alembic_version").fetchone()[0] == HEAD_REVISION
        assert _request_rows(connection) == after["requests"]
        assert connection.execute("SELECT snapshot_json FROM plans WHERE id = 2").fetchone()[0] == (
            documents["accepted"]
        )

    # Настоящий restore в отдельную временную базу, не поверх пользовательской.
    # Кладём в неё посторонние данные до restore, чтобы доказать замену, а не чтение копии.
    isolated = tmp_path / "restored.db"
    with closing(sqlite3.connect(isolated)) as connection:
        connection.execute("CREATE TABLE sentinel(value TEXT)")
        connection.execute("INSERT INTO sentinel VALUES ('stale')")
        connection.commit()
    saved = restore_db(copies[0], isolated, tmp_path / "restore-safety")
    assert saved != isolated and saved.exists()  # safety-копия посторонней базы сохранена
    with closing(sqlite3.connect(saved)) as connection:
        assert connection.execute("SELECT value FROM sentinel").fetchone() == ("stale",)
    restored_snapshot = _pre_migration_snapshot(isolated)
    assert restored_snapshot["revision"] == PRE_PERIOD_REVISION
    assert restored_snapshot["tables"] == before["tables"]
    assert restored_snapshot["requests"] == before["requests"]
    assert restored_snapshot["request_docs"] == before["request_docs"]
    with closing(sqlite3.connect(isolated)) as connection:
        assert connection.execute(
            "SELECT name FROM sqlite_master WHERE name='sentinel'",
        ).fetchone() is None
        assert connection.execute("PRAGMA integrity_check").fetchone()[0] == "ok"
        assert connection.execute(
            "SELECT bought FROM shopping_checks ORDER BY ingredient_id",
        ).fetchall() == [(1,), (0,)]
        assert connection.execute(
            "SELECT price_kopecks FROM price_observations",
        ).fetchone()[0] == 9999

    # Домен читает восстановленные рецепты с ручными полями, профиль, цены и галочки.
    copy_engine = make_engine(isolated)
    try:
        with session_scope(make_session_factory(copy_engine)) as session:
            profile = ProfileService(session).get_profile()
            assert profile is not None and profile.no_repeat_days == 3
            catalog = CatalogService(session)
            restored_recipe = catalog.get_recipe(1)
            assert restored_recipe.description == "Проверено вручную"
            assert restored_recipe.manual_overrides[0].basis == "кухонные весы"
            assert catalog.get_recipe(2).status == "needs_review"
            prices = PricesService(session)
            store = prices.get_store(1)
            assert store.chain == "lenta" and store.external_store_id == "1453"
            assert prices.confirmed_mappings(1) == [
                IngredientMapping(ingredient_id=1, store_id=1, sku="100", status="confirmed"),
            ]
            planner = PlannerService(session)
            assert planner.shopping_checks(2) == {1: True, 2: False}
            # Копия осталась в схеме до миграции: анкета без start_date читается сервисом
            # как ISO-неделя, а старое принятое меню открывается по прежнему ключу.
            legacy_service = ProfileService(session).get_week_request("2020-W01")
            assert legacy_service is not None
            legacy_doc, legacy_version = legacy_service
            assert legacy_version == 4
            assert legacy_doc.schema_version == version
            assert legacy_doc.start_date.isoformat() == "2019-12-30"
            old_plan = planner.get_active_plan("2020-W01")
            assert old_plan is not None and old_plan.revision == 2
            assert old_plan.request_snapshot.start_date.isoformat() == "2019-12-30"
    finally:
        copy_engine.dispose()

    # Веб-представление и PDF на копии читают старый снимок и настоящую котировку.
    web_engine = make_engine(isolated)
    settings = Settings(values={**DEFAULTS, "db_path": str(isolated),
                                "out_dir": str(tmp_path / "out")})
    monkeypatch.setattr(pages, "load_settings", lambda: settings, raising=False)
    monkeypatch.setattr(main.app.state, "session_factory", make_session_factory(web_engine),
                        raising=False)
    monkeypatch.setattr(main.app.state, "settings", settings, raising=False)
    client = TestClient(main.app, base_url="http://127.0.0.1", client=("127.0.0.1", 50000))
    try:
        page = client.get("/plan?id=2")
        assert page.status_code == 200, page.text
        assert "2019-12-30" in page.text and "2020-01-05" in page.text
        assert "30.12.2019" in page.text and "05.01.2020" in page.text
        assert "399.96" in page.text
        response = client.get("/pdf?id=2")
        assert response.status_code == 200, response.text
        assert response.headers["content-type"] == "application/pdf"
        pdf_path = tmp_path / "copy.pdf"
        pdf_path.write_bytes(response.content)
        import pymupdf
        with pymupdf.open(pdf_path) as pdf:  # type: ignore[no-untyped-call]
            raw = " ".join(page_text.get_text() for page_text in pdf)
        text = " ".join(raw.split())
        assert "Меню на 7 дней: 2019-12-30 — 2020-01-05" in text
        assert "Сумма покупки 399.96 ₽" in text
        assert "Пн 30.12.2019" in text
        assert "Вт 31.12.2019" in text
    finally:
        client.close()
        web_engine.dispose()

    # Просмотр копии не переписал старый снимок.
    after_view = _pre_migration_snapshot(isolated)
    assert after_view["tables"] == before["tables"]
    assert after_view["requests"] == before["requests"]

    # Restore эксклюзивен: обычный доступ к той же базе в это время невозможен.
    with application_lock(isolated, shared=True), pytest.raises(RuntimeError, match="остановите"):
        restore_db(copies[0], isolated, tmp_path / "restore-blocked")

    # Повторный upgrade head не создаёт лишнюю копию и не переписывает данные.
    stable = _pre_migration_snapshot(db_path)
    command.upgrade(cfg, "head")
    assert list((tmp_path / "backups").glob("mp-backup-*.db")) == copies
    assert _pre_migration_snapshot(db_path) == stable
