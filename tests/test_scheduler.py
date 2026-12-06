"""Weekly scheduler tests: frozen time, real SQLite, no live sources or timed sleeps."""
from __future__ import annotations

import asyncio
import json
import threading
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from typing import Literal
from zoneinfo import ZoneInfo

import pytest
from sqlalchemy import event, select
from sqlalchemy.orm import Session, sessionmaker

from app.db.models import FamilyProfileRow, JobLogRow, PlanRow, WeekRequestRow
from app.scheduler import WeeklyPriceUpdater, latest_saturday_due
from app.services.contracts import FamilyProfile
from app.services.prices.refresh import RefreshReport
from app.services.profile import ProfileService

SATURDAY = datetime(2026, 12, 5, 7, tzinfo=UTC)


@dataclass
class FrozenClock:
    now: datetime = SATURDAY

    def __call__(self) -> datetime:
        return self.now


def _save_profile(factory: sessionmaker[Session], store_id: int | None = 1) -> None:
    with factory.begin() as session:
        ProfileService(session).save_profile(FamilyProfile(store_id=store_id))


def _add_job(
    factory: sessionmaker[Session],
    *,
    store_id: int = 1,
    status: str = "ok",
    finished_at: datetime | None = SATURDAY,
    job: str | None = None,
) -> int:
    with factory.begin() as session:
        row = JobLogRow(
            job=job or f"prices_refresh:{store_id}",
            status=status,
            started_at=(SATURDAY - timedelta(hours=1)).isoformat(),
            finished_at=finished_at.isoformat() if finished_at is not None else None,
            details_json=json.dumps({"issues": ["original issue"], "store_id": store_id}),
        )
        session.add(row)
        session.flush()
        return row.id


class RecordingRefresh:
    def __init__(
        self,
        clock: FrozenClock,
        *,
        status: Literal["ok", "partial", "error"] = "ok",
        failure: Exception | None = None,
    ) -> None:
        self.clock = clock
        self.status = status
        self.failure = failure
        self.calls: list[int] = []

    async def __call__(self, factory: sessionmaker[Session], store_id: int) -> RefreshReport:
        self.calls.append(store_id)
        if self.failure is not None:
            raise self.failure
        job_id = _add_job(factory, store_id=store_id, status=self.status, finished_at=self.clock())
        return RefreshReport(
            job_id=job_id,
            store_id=store_id,
            status=self.status,
            observations_received=1 if self.status == "ok" else 0,
            issues=() if self.status == "ok" else ("source unavailable",),
        )


@pytest.mark.parametrize(
    ("now", "expected"),
    [
        (SATURDAY - timedelta(microseconds=1), SATURDAY - timedelta(days=7)),
        (SATURDAY, SATURDAY),
        (SATURDAY + timedelta(days=6, hours=23), SATURDAY),
        (SATURDAY + timedelta(days=7), SATURDAY + timedelta(days=7)),
        (datetime(2027, 1, 1, 23, tzinfo=UTC), datetime(2026, 12, 26, 7, tzinfo=UTC)),
        (SATURDAY.astimezone(ZoneInfo("Asia/Tokyo")), SATURDAY),
    ],
)
def test_latest_saturday_moscow_boundary(now: datetime, expected: datetime) -> None:
    due = latest_saturday_due(now)
    assert due == expected
    assert due.tzinfo == ZoneInfo("Europe/Moscow")
    assert due.hour == 10
    assert due.weekday() == 5


def test_latest_saturday_rejects_naive() -> None:
    with pytest.raises(ValueError, match="timezone-aware"):
        latest_saturday_due(datetime(2026, 12, 5, 10))


async def test_before_saturday_skips_previous_success_then_refreshes_at_ten(
    session_factory: sessionmaker[Session],
) -> None:
    _save_profile(session_factory)
    _add_job(session_factory, finished_at=SATURDAY - timedelta(days=7))
    clock = FrozenClock(SATURDAY - timedelta(microseconds=1))
    refresh = RecordingRefresh(clock)
    updater = WeeklyPriceUpdater(session_factory, refresh=refresh, clock=clock)
    assert await updater.tick() is None
    assert refresh.calls == []
    clock.now = SATURDAY
    report = await updater.tick()
    assert report is not None and report.status == "ok" and report.store_id == 1
    assert refresh.calls == [1]


async def test_success_in_window_survives_scheduler_restart(
    session_factory: sessionmaker[Session],
) -> None:
    _save_profile(session_factory)
    clock = FrozenClock(SATURDAY + timedelta(hours=4))
    refresh = RecordingRefresh(clock)
    assert await WeeklyPriceUpdater(session_factory, refresh=refresh, clock=clock).tick() is not None
    assert await WeeklyPriceUpdater(session_factory, refresh=refresh, clock=clock).tick() is None
    assert refresh.calls == [1]


async def test_concurrent_ticks_refresh_only_once(session_factory: sessionmaker[Session]) -> None:
    _save_profile(session_factory)
    clock = FrozenClock()
    refresh = RecordingRefresh(clock)
    updater = WeeklyPriceUpdater(session_factory, refresh=refresh, clock=clock)
    reports = await asyncio.gather(updater.tick(), updater.tick(), updater.tick())
    assert sum(report is not None for report in reports) == 1
    assert refresh.calls == [1]


async def test_startup_catches_missed_week_and_resume_recomputes_due(
    session_factory: sessionmaker[Session],
) -> None:
    _save_profile(session_factory)
    _add_job(session_factory, finished_at=SATURDAY - timedelta(days=21))
    clock = FrozenClock(SATURDAY + timedelta(days=2))
    refresh = RecordingRefresh(clock)
    updater = WeeklyPriceUpdater(session_factory, refresh=refresh, clock=clock)
    assert await updater.tick() is not None
    assert await updater.tick() is None
    clock.now += timedelta(days=14)
    assert await updater.tick() is not None
    assert refresh.calls == [1, 1]


async def test_selected_store_changes_have_independent_windows(
    session_factory: sessionmaker[Session],
) -> None:
    _save_profile(session_factory)
    clock = FrozenClock()
    refresh = RecordingRefresh(clock)
    updater = WeeklyPriceUpdater(session_factory, refresh=refresh, clock=clock)
    assert await updater.tick() is not None
    _save_profile(session_factory, store_id=2)
    assert await updater.tick() is not None
    _save_profile(session_factory, store_id=1)
    assert await updater.tick() is None
    assert refresh.calls == [1, 2]


@pytest.mark.parametrize("saved_profile", [False, True])
async def test_no_saved_store_does_not_refresh(
    session_factory: sessionmaker[Session], saved_profile: bool,
) -> None:
    if saved_profile:
        _save_profile(session_factory, store_id=None)
    with session_factory.begin() as session:
        session.add(WeekRequestRow(
            week_key="2026-W50", version=1, document_json='{"store_id": 9}',
            updated_at=SATURDAY.isoformat(),
        ))
    clock = FrozenClock()
    refresh = RecordingRefresh(clock)
    updater = WeeklyPriceUpdater(session_factory, refresh=refresh, clock=clock)
    assert await updater.tick() is None
    assert refresh.calls == []
    _save_profile(session_factory, store_id=2)
    assert await updater.tick() is not None
    assert refresh.calls == [2]


@pytest.mark.parametrize("status", ["partial", "error"])
async def test_failed_report_attempts_once_until_restart_and_logs_issue(
    session_factory: sessionmaker[Session],
    caplog: pytest.LogCaptureFixture,
    status: Literal["partial", "error"],
) -> None:
    _save_profile(session_factory)
    clock = FrozenClock()
    refresh = RecordingRefresh(clock, status=status)
    updater = WeeklyPriceUpdater(session_factory, refresh=refresh, clock=clock)
    report = await updater.tick()
    assert report is not None and report.status == status
    assert await updater.tick() is None
    assert "source unavailable" in caplog.text
    restarted = WeeklyPriceUpdater(session_factory, refresh=refresh, clock=clock)
    assert await restarted.tick() is not None
    assert await restarted.tick() is None
    assert refresh.calls == [1, 1]
    clock.now += timedelta(days=7)
    assert await updater.tick() is not None
    assert refresh.calls == [1, 1, 1]


async def test_fatal_refresh_exception_does_not_retry_until_new_window(
    session_factory: sessionmaker[Session], caplog: pytest.LogCaptureFixture,
) -> None:
    _save_profile(session_factory)
    clock = FrozenClock()
    refresh = RecordingRefresh(clock, failure=RuntimeError("adapter broke"))
    updater = WeeklyPriceUpdater(session_factory, refresh=refresh, clock=clock)
    assert await updater.tick() is None
    assert await updater.tick() is None
    assert refresh.calls == [1]
    assert "adapter broke" in caplog.text
    clock.now += timedelta(days=7)
    assert await updater.tick() is None
    assert refresh.calls == [1, 1]
    assert await WeeklyPriceUpdater(session_factory, refresh=refresh, clock=clock).tick() is None
    assert refresh.calls == [1, 1, 1]


async def test_old_running_jobs_cancelled_once_without_becoming_success(
    session_factory: sessionmaker[Session],
) -> None:
    _save_profile(session_factory)
    interrupted_id = _add_job(session_factory, status="running", finished_at=None)
    other_store_id = _add_job(session_factory, store_id=2, status="running", finished_at=None)
    unrelated_id = _add_job(session_factory, job="catalog_import", status="running", finished_at=None)
    clock = FrozenClock()
    refresh = RecordingRefresh(clock, status="error")
    updater = WeeklyPriceUpdater(session_factory, refresh=refresh, clock=clock)
    assert await updater.tick() is not None
    with session_factory() as session:
        for job_id in (interrupted_id, other_store_id):
            row = session.get(JobLogRow, job_id)
            assert row is not None
            assert row.status == "cancelled" and row.finished_at == SATURDAY.isoformat()
            details = json.loads(row.details_json)
            assert "stopped" in details["recovery_reason"]
            assert details["issues"] == ["original issue"]
        unrelated = session.get(JobLogRow, unrelated_id)
        assert unrelated is not None and unrelated.status == "running"
    current_id = _add_job(session_factory, status="running", finished_at=None)
    assert await updater.tick() is None
    with session_factory() as session:
        current = session.get(JobLogRow, current_id)
        assert current is not None and current.status == "running"
    assert refresh.calls == [1]


async def test_interrupted_jobs_recovered_even_without_profile(
    session_factory: sessionmaker[Session],
) -> None:
    job_id = _add_job(session_factory, status="running", finished_at=None)
    clock = FrozenClock()
    refresh = RecordingRefresh(clock)
    assert await WeeklyPriceUpdater(session_factory, refresh=refresh, clock=clock).tick() is None
    with session_factory() as session:
        row = session.get(JobLogRow, job_id)
        assert row is not None and row.status == "cancelled"
    assert refresh.calls == []


async def test_tick_does_not_mutate_profile_request_or_accepted_menu(
    session_factory: sessionmaker[Session],
) -> None:
    _save_profile(session_factory)
    with session_factory.begin() as session:
        request = WeekRequestRow(
            week_key="2026-W50", version=2, document_json='{"store_id": 7}',
            updated_at=SATURDAY.isoformat(),
        )
        session.add(request)
        session.flush()
        session.add(PlanRow(
            week_request_id=request.id, request_version=2, revision=3, state="accepted",
            is_active=1, snapshot_json='{"price_snapshot": "old"}', created_at=SATURDAY.isoformat(),
        ))
    tables = [FamilyProfileRow.__table__, WeekRequestRow.__table__, PlanRow.__table__]
    with session_factory() as session:
        before = [list(session.execute(select(table))) for table in tables]
    clock = FrozenClock()
    refresh = RecordingRefresh(clock)
    assert await WeeklyPriceUpdater(session_factory, refresh=refresh, clock=clock).tick() is not None
    with session_factory() as session:
        after = [list(session.execute(select(table))) for table in tables]
    assert after == before
    assert refresh.calls == [1]


async def test_run_stop_pre_set_does_not_touch_jobs(session_factory: sessionmaker[Session]) -> None:
    _save_profile(session_factory)
    job_id = _add_job(session_factory, status="running", finished_at=None)
    clock = FrozenClock()
    refresh = RecordingRefresh(clock)
    stop = asyncio.Event()
    stop.set()
    await WeeklyPriceUpdater(session_factory, refresh=refresh, clock=clock).run(stop)
    assert refresh.calls == []
    with session_factory() as session:
        row = session.get(JobLogRow, job_id)
        assert row is not None and row.status == "running"


class ObservedStop(asyncio.Event):
    def __init__(self) -> None:
        super().__init__()
        self.waiting = asyncio.Event()

    async def wait(self) -> Literal[True]:
        self.waiting.set()
        await super().wait()
        return True


async def test_run_stop_wakes_idle_wait_without_delay(session_factory: sessionmaker[Session]) -> None:
    clock = FrozenClock()
    refresh = RecordingRefresh(clock)
    stop = ObservedStop()
    task = asyncio.create_task(WeeklyPriceUpdater(session_factory, refresh=refresh, clock=clock).run(stop))
    await asyncio.wait_for(stop.waiting.wait(), timeout=1)
    stop.set()
    await asyncio.wait_for(task, timeout=1)
    assert refresh.calls == []


async def test_run_cancellation_propagates_during_idle_wait(
    session_factory: sessionmaker[Session],
) -> None:
    clock = FrozenClock()
    refresh = RecordingRefresh(clock)
    stop = ObservedStop()
    task = asyncio.create_task(WeeklyPriceUpdater(session_factory, refresh=refresh, clock=clock).run(stop))
    await asyncio.wait_for(stop.waiting.wait(), timeout=1)
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task
    assert refresh.calls == []


async def test_run_cancellation_awaits_refresh_cleanup(session_factory: sessionmaker[Session]) -> None:
    _save_profile(session_factory)
    started = asyncio.Event()
    cleaned_up = asyncio.Event()

    async def refresh(factory: sessionmaker[Session], store_id: int) -> RefreshReport:
        started.set()
        try:
            await asyncio.Event().wait()
        finally:
            cleaned_up.set()
        raise AssertionError("cancelled refresh must not return")

    updater = WeeklyPriceUpdater(session_factory, refresh=refresh, clock=FrozenClock())
    task = asyncio.create_task(updater.run(asyncio.Event()))
    await asyncio.wait_for(started.wait(), timeout=1)
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task
    assert cleaned_up.is_set()
    assert await updater.tick() is None


async def test_run_polls_new_window_after_fatal_exception(
    session_factory: sessionmaker[Session],
) -> None:
    _save_profile(session_factory)
    clock = FrozenClock()
    stop = asyncio.Event()
    calls: list[int] = []

    async def refresh(factory: sessionmaker[Session], store_id: int) -> RefreshReport:
        calls.append(store_id)
        if len(calls) == 1:
            clock.now += timedelta(days=7)
            raise RuntimeError("source failed")
        stop.set()
        return RefreshReport(job_id=1, store_id=store_id, status="ok", observations_received=0, issues=())

    updater = WeeklyPriceUpdater(session_factory, refresh=refresh, clock=clock, poll_seconds=0)
    await asyncio.wait_for(updater.run(stop), timeout=1)
    assert calls == [1, 1]


async def test_run_cancellation_waits_for_sqlite_before_shutdown(
    session_factory: sessionmaker[Session],
) -> None:
    entered = asyncio.Event()
    release = threading.Event()
    finished = threading.Event()
    loop = asyncio.get_running_loop()

    def block_query(*args: object) -> None:
        loop.call_soon_threadsafe(entered.set)
        if not release.wait(timeout=1):
            raise AssertionError("SQLite operation was not released")
        finished.set()

    event.listen(session_factory.kw["bind"], "before_cursor_execute", block_query, once=True)
    updater = WeeklyPriceUpdater(session_factory, clock=FrozenClock())
    task = asyncio.create_task(updater.run(asyncio.Event()))
    try:
        await asyncio.wait_for(entered.wait(), timeout=1)
        task.cancel()
        await asyncio.sleep(0)
        cancellation_waited = not task.done()
    finally:
        release.set()
    with pytest.raises(asyncio.CancelledError):
        await task
    assert cancellation_waited
    assert finished.is_set()


async def test_manual_job_started_after_scheduler_is_not_cancelled_or_duplicated(
    session_factory: sessionmaker[Session],
) -> None:
    _save_profile(session_factory)
    clock = FrozenClock()
    refresh = RecordingRefresh(clock)
    updater = WeeklyPriceUpdater(session_factory, refresh=refresh, clock=clock)
    clock.now += timedelta(seconds=1)
    job_id = _add_job(session_factory, status="running", finished_at=None)
    with session_factory.begin() as session:
        job = session.get(JobLogRow, job_id)
        assert job is not None
        job.started_at = clock.now.isoformat()
    clock.now += timedelta(seconds=1)
    assert await updater.tick() is None
    with session_factory() as session:
        job = session.get(JobLogRow, job_id)
        assert job is not None and job.status == "running"
    assert refresh.calls == []
    with session_factory.begin() as session:
        job = session.get(JobLogRow, job_id)
        assert job is not None
        job.status = "ok"
        job.finished_at = clock.now.isoformat()
    assert await updater.tick() is None
    clock.now += timedelta(days=7)
    assert await updater.tick() is not None
    assert refresh.calls == [1]
