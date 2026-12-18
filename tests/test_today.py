"""P2-08: страница «Сегодня» и отметки «приготовлено».

Сервис (`CookingService`) и веб-слой (`app/web/routes/today.py`) проверяются
офлайн на временной SQLite (схема создаётся миграциями Alembic). Роутер
подключается к отдельному экземпляру `FastAPI` с middleware проекта — так
тест не зависит от того, подключён ли `today_router` в `app/main.py`
(подключение делает интегратор).
"""
from __future__ import annotations

from collections.abc import Iterator
from datetime import date
from pathlib import Path
from typing import Any
from urllib.parse import urlencode

import pytest
from alembic import command
from alembic.config import Config
from fastapi import FastAPI
from fastapi.testclient import TestClient
from sqlalchemy.orm import Session, sessionmaker

from app.config import DEFAULTS, Settings
from app.db.models import CookedMarkRow, PlanRow
from app.db.session import make_engine, make_session_factory, session_scope
from app.errors import BadInputError
from app.services.contracts import MenuRequest
from app.services.cooking import CookingService, parse_today, today_in_moscow
from app.services.profile.service import ProfileService
from app.web.routes.today import router as today_router
from app.web.security import LocalOnlyMiddleware
from app.web.session import SessionMiddleware
from tests.factories import make_plan, make_request

Fields = dict[str, str]
MONDAY = date(2026, 12, 7)  # день 0 недельного плана 2026-W50
WEDNESDAY = date(2026, 12, 9)  # день 2


@pytest.fixture()
def alembic_factory(tmp_path: Path) -> Iterator[sessionmaker[Session]]:
    db_path = tmp_path / "today.db"
    cfg = Config("alembic.ini")
    cfg.set_main_option("sqlalchemy.url", f"sqlite:///{db_path}")
    cfg.attributes["backup_dir"] = tmp_path / "backups"
    command.upgrade(cfg, "head")
    engine = make_engine(db_path)
    yield make_session_factory(engine)
    engine.dispose()


def _store_accepted_plan(factory: sessionmaker[Session]) -> int:
    """Сохранить принятый план недели 2026-W50 и вернуть id строки в `plans`."""
    request = make_request()
    plan = make_plan(request)
    with session_scope(factory) as session:
        version = ProfileService(session).save_week_request(request)
        row = PlanRow(
            week_request_id=1, request_version=version, revision=1, state="accepted",
            is_active=1, snapshot_json=plan.model_dump_json(),
            created_at="2026-12-01T00:00:00+00:00",
        )
        session.add(row)
        session.flush()
        return row.id


def _today_client(factory: sessionmaker[Session], tmp_path: Path) -> TestClient:
    settings = Settings(values={
        **DEFAULTS, "db_path": str(tmp_path / "today.db"),
        "backup_dir": str(tmp_path / "backups"), "log_dir": str(tmp_path / "logs"),
        "out_dir": str(tmp_path / "out"), "raw_dir": str(tmp_path / "raw"),
        "imports_dir": str(tmp_path / "imports"), "seed_dir": str(tmp_path / "seed"),
        "source_checks_dir": str(tmp_path / "checks"),
    })
    application = FastAPI()
    application.state.session_factory = factory
    application.state.settings = settings
    application.add_middleware(LocalOnlyMiddleware)
    application.add_middleware(SessionMiddleware)
    application.include_router(today_router)
    return TestClient(application, base_url="http://127.0.0.1", client=("127.0.0.1", 50000))


def _post(client: TestClient, path: str, data: Fields) -> Any:
    values: Fields = {"csrf_token": client.cookies.get("mp_csrf", ""), **data}
    return client.post(
        path, content=urlencode(values),
        headers={"Content-Type": "application/x-www-form-urlencoded"},
        follow_redirects=False,
    )


@pytest.fixture()
def client(tmp_path: Path, alembic_factory: sessionmaker[Session]) -> Iterator[TestClient]:
    with _today_client(alembic_factory, tmp_path) as http:
        assert http.get("/today").status_code == 200
        yield http


def test_parse_today_is_safe() -> None:
    assert parse_today("2026-12-07") == date(2026, 12, 7)
    for bad in ("", "   ", "2026-13-40", "07.12.2026", "2026-12-07; DROP TABLE", "2026-1-1"):
        assert parse_today(bad) is None
    assert parse_today(None) is None
    assert isinstance(today_in_moscow(), date)


def test_service_day_dishes_and_marks_are_idempotent(alembic_factory: sessionmaker[Session]) -> None:
    plan_id = _store_accepted_plan(alembic_factory)
    with session_scope(alembic_factory) as session:
        service = CookingService(session)
        view = service.today(WEDNESDAY, "session-a")
        assert view.state == "day" and view.day_index == 2 and view.plan_id == plan_id
        assert [dish.meal for dish in view.dishes] == ["zavtrak", "obed", "uzhin"]
        assert all(not dish.cooked for dish in view.dishes)
        assert view.dishes[0].recipe is not None
        assert view.dishes[0].recipe.title_ru == "Каша овсяная"
        assert [portion.label for portion in view.dishes[0].portions] == ["Аня", "Борис"]
        assert view.dishes[0].portions[0].kcal is not None
        assert view.plan is not None
        assert service.recipe_titles(view.plan).get(1) == "Каша овсяная"

        # Отметка: повтор идемпотентен, сессии разделены, снимок плана не меняется.
        stored_before = session.get(PlanRow, plan_id).snapshot_json  # type: ignore[union-attr]
        service.set_cooked(plan_id, 2, "obed", 0, "session-a")
        assert session.query(CookedMarkRow).count() == 1
        service.set_cooked(plan_id, 2, "obed", 0, "session-a")
        session.flush()
        assert session.query(CookedMarkRow).count() == 1
        again = CookingService(session).today(WEDNESDAY, "session-a")
        assert again.dishes[1].cooked and again.dishes[1].cooked_at is not None
        assert again.dishes[0].cooked is False
        other = CookingService(session).today(WEDNESDAY, "session-b")
        assert other.dishes[1].cooked is False
        # Снятие отметки удаляет строку.
        service.set_cooked(plan_id, 2, "obed", 0, "session-a", cooked=False)
        assert session.query(CookedMarkRow).count() == 0
        session.flush()
        assert session.get(PlanRow, plan_id).snapshot_json == stored_before  # type: ignore[union-attr]


def test_service_rejects_unknown_slots_and_drafts(alembic_factory: sessionmaker[Session]) -> None:
    plan_id = _store_accepted_plan(alembic_factory)
    with session_scope(alembic_factory) as session:
        service = CookingService(session)
        for args in ((plan_id, 7, "zavtrak", 0), (plan_id, 0, "bogus", 0),
                     (plan_id, 0, "zavtrak", 1), (plan_id, -1, "obed", 0)):
            with pytest.raises(BadInputError):
                service.set_cooked(*args, "session-a")
        with pytest.raises(LookupError):
            service.set_cooked(9999, 0, "zavtrak", 0, "session-a")
        stored = session.get(PlanRow, plan_id)
        assert stored is not None
        draft = PlanRow(
            week_request_id=1, request_version=2, revision=2, state="draft", is_active=0,
            snapshot_json=stored.snapshot_json, created_at="2026-12-02T00:00:00+00:00",
        )
        session.add(draft)
        session.flush()
        with pytest.raises(BadInputError):
            service.set_cooked(draft.id, 0, "zavtrak", 0, "session-a")


def test_service_outside_period_and_no_plan(alembic_factory: sessionmaker[Session]) -> None:
    _store_accepted_plan(alembic_factory)
    with session_scope(alembic_factory) as session:
        service = CookingService(session)
        before = service.today(date(2026, 12, 1), "session-a")
        assert before.state == "before" and before.dishes == ()
        assert before.start_date == MONDAY and before.end_date == date(2026, 12, 13)
        after = service.today(date(2026, 12, 20), "session-a")
        assert after.state == "after" and after.dishes == ()
        for row in session.query(PlanRow).all():
            row.is_active = 0
            row.state = "superseded"
        session.flush()
        assert CookingService(session).today(WEDNESDAY, "session-a").state == "no_plan"


def test_web_today_page_and_cooked_mark(client: TestClient,
                                       alembic_factory: sessionmaker[Session]) -> None:
    plan_id = _store_accepted_plan(alembic_factory)
    page = client.get("/today?date=2026-12-09")
    assert page.status_code == 200, page.text
    body = page.text
    assert "Что готовить 09.12.2026" in body
    assert "Каша овсяная" in body
    assert "Завтрак" in body and "Обед" in body and "Ужин" in body
    assert "Аня — 1,5" in body and "порции" in body
    assert "450\u00a0г" in body and "600 ккал" in body
    assert "Ещё не отмечено как приготовленное." in body
    assert 'action="/today/cooked"' in body
    assert f'href="/plan?id={plan_id}"' in body

    mark = _post(client, "/today/cooked", {
        "plan_id": str(plan_id), "day": "2", "meal": "zavtrak", "slot_index": "0",
        "cooked": "1", "return": "/today?date=2026-12-09",
    })
    assert mark.status_code == 303, mark.text
    assert mark.headers["location"] == "/today?date=2026-12-09"
    again = _post(client, "/today/cooked", {
        "plan_id": str(plan_id), "day": "2", "meal": "zavtrak", "slot_index": "0",
        "cooked": "1", "return": "/today?date=2026-12-09",
    })
    assert again.status_code == 303
    with session_scope(alembic_factory) as session:
        rows = session.query(CookedMarkRow).all()
        assert len(rows) == 1 and rows[0].meal == "zavtrak" and rows[0].day == 2
    updated = client.get("/today?date=2026-12-09")
    assert updated.status_code == 200
    assert "✓ приготовлено" in updated.text
    assert "Снять отметку «приготовлено»" in updated.text
    other_day = client.get("/today?date=2026-12-10")
    assert other_day.status_code == 200 and "✓ приготовлено" not in other_day.text

    unmark = _post(client, "/today/cooked", {
        "plan_id": str(plan_id), "day": "2", "meal": "zavtrak", "slot_index": "0",
        "cooked": "0", "return": "/today?date=2026-12-09",
    })
    assert unmark.status_code == 303
    assert "✓ приготовлено" not in client.get("/today?date=2026-12-09").text


def test_web_today_requires_csrf_and_safe_return(client: TestClient,
                                                 alembic_factory: sessionmaker[Session]) -> None:
    plan_id = _store_accepted_plan(alembic_factory)
    bad = client.post(
        "/today/cooked",
        content=urlencode({"plan_id": str(plan_id), "day": "0", "meal": "zavtrak",
                           "slot_index": "0", "cooked": "1"}),
        headers={"Content-Type": "application/x-www-form-urlencoded"},
        follow_redirects=False,
    )
    assert bad.status_code == 403
    hijack = _post(client, "/today/cooked", {
        "plan_id": str(plan_id), "day": "0", "meal": "zavtrak", "slot_index": "0",
        "cooked": "1", "return": "https://evil.example/",
    })
    assert hijack.status_code == 303 and hijack.headers["location"] == "/today"
    # Неизвестный слот — доменная BadInputError (400) на уровне сервиса;
    # маппинг в error.html делает обработчик исключений `app/main.py`.
    from app.services.cooking import CookingService

    with session_scope(alembic_factory) as session, pytest.raises(BadInputError):
        CookingService(session).set_cooked(plan_id, 0, "bogus", 0, "session-a")


def test_web_today_outside_period_and_no_plan(client: TestClient,
                                             alembic_factory: sessionmaker[Session]) -> None:
    empty = client.get("/today")
    assert empty.status_code == 200 and "Принятого меню пока нет" in empty.text
    _store_accepted_plan(alembic_factory)
    before = client.get("/today?date=2026-12-01")
    assert before.status_code == 200
    assert "Меню начинается 07.12.2026" in before.text
    after = client.get("/today?date=2026-12-31")
    assert after.status_code == 200 and "Меню закончилось 13.12.2026" in after.text
    bogus = client.get("/today?date=not-a-date")
    assert bogus.status_code == 200 and "Что готовить" in bogus.text


def test_web_today_for_month_plan_offset(alembic_factory: sessionmaker[Session],
                                         tmp_path: Path) -> None:
    """Месячное меню: день определяется по `start_date` + смещение, а не по ISO-неделе."""
    request = MenuRequest.model_validate({
        **make_request().model_dump(),
        "week_key": "2026-12-01-P31", "start_date": date(2026, 12, 1),
        "duration_days": 31, "shopping_date": date(2026, 11, 30),
    })
    # Собираем снимок плана с 93 слотами: фабричные 21 слот повторяем на 31 день.
    week_plan = make_plan()
    entries = [
        entry.model_copy(update={"day": entry.day + week * 7})
        for week in range(5) for entry in week_plan.entries if entry.day + week * 7 < 31
    ]
    plan = week_plan.model_copy(update={
        "week_key": request.week_key, "request_snapshot": request, "entries": entries,
    })
    with session_scope(alembic_factory) as session:
        version = ProfileService(session).save_week_request(request)
        session.add(PlanRow(
            week_request_id=1, request_version=version, revision=1, state="accepted",
            is_active=1, snapshot_json=plan.model_dump_json(),
            created_at="2026-12-01T00:00:00+00:00",
        ))
    with _today_client(alembic_factory, tmp_path) as http:
        page = http.get("/today?date=2026-12-05")
        assert page.status_code == 200, page.text
        assert "Что готовить 05.12.2026" in page.text
        assert "Каша овсяная" in page.text
        assert "Меню начинается" not in page.text
        with session_scope(alembic_factory) as session, pytest.raises(BadInputError):
            CookingService(session).set_cooked(1, 0, "perekus", 0, "session-a")


def test_alembic_head_has_cooked_marks(tmp_path: Path) -> None:
    from sqlalchemy import inspect

    db_path = tmp_path / "schema.db"
    cfg = Config("alembic.ini")
    cfg.set_main_option("sqlalchemy.url", f"sqlite:///{db_path}")
    cfg.attributes["backup_dir"] = tmp_path / "backups"
    command.upgrade(cfg, "head")
    engine = make_engine(db_path)
    try:
        assert "cooked_marks" in set(inspect(engine).get_table_names())
    finally:
        engine.dispose()
