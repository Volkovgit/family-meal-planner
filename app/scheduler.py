"""Opt-in weekly price refresh while the local application is running."""
from __future__ import annotations

import asyncio
import json
from collections.abc import Awaitable, Callable
from contextlib import suppress
from datetime import UTC, datetime, timedelta
from zoneinfo import ZoneInfo

from sqlalchemy import and_, or_, select
from sqlalchemy.orm import Session, sessionmaker

from app.db.models import JobLogRow
from app.log import get_logger
from app.services.prices.refresh import RefreshReport, refresh_store
from app.services.profile import ProfileService

log = get_logger(__name__)
_MOSCOW = ZoneInfo("Europe/Moscow")
_RESTART_REASON = "Application stopped before price refresh completed; recovered on startup."


def latest_saturday_due(now: datetime) -> datetime:
    """Return the latest Saturday at 10:00 Moscow time, including now."""
    if now.utcoffset() is None:
        raise ValueError("now must be timezone-aware")
    local = now.astimezone(_MOSCOW)
    due = (local - timedelta(days=(local.weekday() - 5) % 7)).replace(
        hour=10, minute=0, second=0, microsecond=0
    )
    return due if due <= local else due - timedelta(days=7)


def _utc_now() -> datetime:
    return datetime.now(UTC)


class WeeklyPriceUpdater:
    def __init__(
        self,
        factory: sessionmaker[Session],
        *,
        refresh: Callable[[sessionmaker[Session], int], Awaitable[RefreshReport]] = refresh_store,
        clock: Callable[[], datetime] = _utc_now,
        poll_seconds: float = 60,
    ) -> None:
        self._factory = factory
        self._refresh = refresh
        self._clock = clock
        self._poll_seconds = poll_seconds
        self._attempted_due: dict[int, datetime] = {}
        self._started_at = self._clock().astimezone(UTC)
        self._recovered = False
        self._lock = asyncio.Lock()

    def _pending_store(self, due: datetime, now: datetime) -> int | None:
        """Keep synchronous SQLite work off the HTTP event loop."""
        with self._factory.begin() as session:
            if not self._recovered:
                interrupted = session.scalars(
                    select(JobLogRow).where(
                        JobLogRow.job.startswith("prices_refresh:"), JobLogRow.status == "running",
                        JobLogRow.started_at < self._started_at.isoformat(),
                    )
                )
                for job in interrupted:
                    details = json.loads(job.details_json)
                    details["recovery_reason"] = _RESTART_REASON
                    job.status = "cancelled"
                    job.finished_at = now.astimezone(UTC).isoformat()
                    job.details_json = json.dumps(details, ensure_ascii=False)
                    log.warning("Interrupted price refresh recovered: job_id=%s", job.id)
            profile = ProfileService(session).get_profile()
            if profile is None or profile.store_id is None:
                return None
            store_id = profile.store_id
            completed = session.scalar(
                select(JobLogRow.id)
                .where(
                    JobLogRow.job == f"prices_refresh:{store_id}",
                    or_(
                        JobLogRow.status == "running",
                        and_(
                            JobLogRow.status == "ok",
                            JobLogRow.finished_at >= due.astimezone(UTC).isoformat(),
                        ),
                    ),
                )
                .limit(1)
            )
            return store_id if completed is None else None

    async def tick(self) -> RefreshReport | None:
        """Catch up once per store/window; failed attempts wait until next week or restart."""
        async with self._lock:
            now = self._clock()
            due = latest_saturday_due(now)
            pending = asyncio.create_task(asyncio.to_thread(self._pending_store, due, now))
            try:
                store_id = await asyncio.shield(pending)
            except asyncio.CancelledError:
                # SQLite work cannot be cancelled; finish it before engine disposal.
                await asyncio.gather(pending, return_exceptions=True)
                raise
            self._recovered = True
            if store_id is None or self._attempted_due.get(store_id) == due:
                return None
            self._attempted_due[store_id] = due
            try:
                report = await self._refresh(self._factory, store_id)
            except Exception:
                log.exception("Scheduled price refresh failed: store_id=%s due=%s", store_id, due)
                return None
            if report.status == "partial":
                log.warning("Scheduled price refresh partial: store_id=%s issues=%s", store_id, report.issues)
            elif report.status == "error":
                log.error("Scheduled price refresh error: store_id=%s issues=%s", store_id, report.issues)
            return report

    async def run(self, stop: asyncio.Event) -> None:
        """Poll without blocking requests; task cancellation propagates to refresh cleanup."""
        while not stop.is_set():
            await self.tick()
            if stop.is_set():
                break
            with suppress(TimeoutError):
                await asyncio.wait_for(stop.wait(), timeout=self._poll_seconds)
