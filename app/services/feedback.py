"""Локальные оценки «нравится / не нравится» и жалобы на состав (P2-12).

Сессия — случайный cookie-id; оценки и жалобы лежат в SQLite на этой машине.
Дизлайк исключает рецепт из подбора, лайк повышает его приоритет.
Оценки привязаны к приёму пищи (`meal_slot`: `any` или конкретный слот).
Жалоба на состав — текст в конверте `recipe_reports.document_json`, видна
администратору в админ-режиме; снимки `Recipe` она не меняет.
"""
from __future__ import annotations

import json
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Literal, cast

from sqlalchemy import delete, func, select
from sqlalchemy.orm import Session

from app.db.models import RecipeFeedbackRow, RecipeReportRow, RecipeRow
from app.errors import BadInputError
from app.log import get_logger
from app.services.contracts import FeedbackScope, FeedbackSlot

log = get_logger(__name__)

Verdict = Literal["like", "dislike"]
REPORT_TEXT_MAX = 2000
REPORT_SCHEMA_VERSION = 1
# Порядок разрешения ничьих в сводной оценке (при равном updated_at побеждает более поздний слот).
_SCOPE_PRIORITY: dict[FeedbackScope, int] = {
    "any": 0,
    "zavtrak": 1,
    "obed": 2,
    "uzhin": 3,
    "perekus": 4,
}


@dataclass(frozen=True)
class RecipeReport:
    """Жалоба на состав рецепта для админ-списка."""

    id: int
    recipe_id: int
    recipe_title: str
    text: str
    status: str
    created_at: datetime


class FeedbackService:
    def __init__(self, session: Session) -> None:
        self._session = session

    def set_verdict(
        self, session_id: str, recipe_id: int, verdict: Verdict,
        meal_slot: FeedbackScope = "any",
    ) -> None:
        """Сохранить оценку слота; повторная заменяет прежнюю."""
        row = self._session.get(RecipeFeedbackRow, (session_id, recipe_id, meal_slot))
        recipe = self._session.get(RecipeRow, recipe_id)
        if recipe is None or recipe.status == "hidden":
            raise LookupError(f"рецепт #{recipe_id} не найден")
        now = datetime.now(UTC).isoformat()
        if row is None:
            self._session.add(RecipeFeedbackRow(
                session_id=session_id, recipe_id=recipe_id, meal_slot=meal_slot,
                verdict=verdict, updated_at=now,
            ))
        else:
            row.verdict = verdict
            row.updated_at = now
        self._session.flush()
        log.info(
            "feedback: сессия %s, рецепт %s/%s -> %s",
            session_id[:8], recipe_id, meal_slot, verdict,
        )

    def scoped_verdicts(
        self, session_id: str,
    ) -> dict[tuple[int, FeedbackScope], Verdict]:
        """Все оценки сессии с привязкой к слоту (`any` и конкретные приёмы)."""
        rows = self._session.scalars(
            select(RecipeFeedbackRow).where(RecipeFeedbackRow.session_id == session_id)
        ).all()
        return {
            (row.recipe_id, cast(FeedbackScope, row.meal_slot)): cast(Verdict, row.verdict)
            for row in rows
        }

    def effective_verdicts(
        self, session_id: str, slot: FeedbackSlot,
    ) -> dict[int, Verdict]:
        """Оценки для приёма: общая (`any`) база, затем перекрытие этого слота."""
        scoped = self.scoped_verdicts(session_id)
        effective = {
            recipe_id: verdict for (recipe_id, scope), verdict in scoped.items()
            if scope == "any"
        }
        effective.update({
            recipe_id: verdict for (recipe_id, scope), verdict in scoped.items()
            if scope == slot
        })
        return effective

    def verdicts(self, session_id: str) -> dict[int, Verdict]:
        """Обратная совместимость: только общие оценки `any`."""
        return {
            recipe_id: verdict
            for (recipe_id, scope), verdict in self.scoped_verdicts(session_id).items()
            if scope == "any"
        }

    def aggregate_verdicts(self, session_id: str) -> dict[int, Verdict]:
        """Сводная оценка рецепта по всем слотам: побеждает более поздняя запись.

        Нужна для обзорных экранов («Все», «Мои оценки», сброс, `/recipes`), где
        важна одна оценка на рецепт. Планировщик продолжает использовать
        `effective_verdicts` (`any` + переопределение конкретного приёма).
        """
        rows = self._session.scalars(
            select(RecipeFeedbackRow).where(RecipeFeedbackRow.session_id == session_id)
        ).all()
        latest: dict[int, tuple[str, int, Verdict]] = {}
        for row in rows:
            scope = cast(FeedbackScope, row.meal_slot)
            candidate = (row.updated_at, _SCOPE_PRIORITY[scope], cast(Verdict, row.verdict))
            previous = latest.get(row.recipe_id)
            if previous is None or candidate[:2] > previous[:2]:
                latest[row.recipe_id] = candidate
        return {recipe_id: verdict for recipe_id, (_, _, verdict) in latest.items()}

    def reset(self, session_id: str) -> int:
        count = self._session.scalar(
            select(func.count()).select_from(RecipeFeedbackRow)
            .where(RecipeFeedbackRow.session_id == session_id)
        ) or 0
        self._session.execute(
            delete(RecipeFeedbackRow).where(RecipeFeedbackRow.session_id == session_id)
        )
        self._session.flush()
        return int(count)

    def remove_verdict(
        self, session_id: str, recipe_id: int, meal_slot: FeedbackScope | None = None,
    ) -> bool:
        """Убрать оценку рецепта; без слота — все оценки рецепта во всех слотах."""
        if meal_slot is None:
            rows = self._session.scalars(
                select(RecipeFeedbackRow).where(
                    RecipeFeedbackRow.session_id == session_id,
                    RecipeFeedbackRow.recipe_id == recipe_id,
                )
            ).all()
            if not rows:
                return False
            for entry in rows:
                self._session.delete(entry)
            self._session.flush()
            log.info(
                "feedback: сессия %s, рецепт %s — убраны все оценки (%s)",
                session_id[:8], recipe_id, len(rows),
            )
            return True
        row = self._session.get(RecipeFeedbackRow, (session_id, recipe_id, meal_slot))
        if row is None:
            return False
        self._session.delete(row)
        self._session.flush()
        log.info(
            "feedback: сессия %s, рецепт %s/%s — оценка убрана",
            session_id[:8], recipe_id, meal_slot,
        )
        return True

    # ------------------------------------------------------- жалобы на состав

    def add_report(self, session_id: str, recipe_id: int, raw_text: str) -> RecipeReport:
        """Сохранить сообщение об ошибке в составе рецепта (P2-12)."""
        text = (raw_text or "").strip()
        if not text:
            raise BadInputError("Опишите, что не так в составе рецепта")
        if len(text) > REPORT_TEXT_MAX:
            raise BadInputError(
                f"Сообщение слишком длинное — сократите до {REPORT_TEXT_MAX} знаков"
            )
        recipe_row = self._session.get(RecipeRow, recipe_id)
        if recipe_row is None or recipe_row.status == "hidden":
            raise LookupError(f"рецепт #{recipe_id} не найден")
        title = _recipe_title(recipe_row)
        now = datetime.now(UTC).isoformat()
        document = {
            "schema_version": REPORT_SCHEMA_VERSION,
            "text": text,
            "recipe_title": title,
            "recipe_revision": recipe_row.revision,
            "session_id": session_id,
        }
        row = RecipeReportRow(
            recipe_id=recipe_id, session_id=session_id, status="new",
            created_at=now, document_json=json.dumps(document, ensure_ascii=False),
        )
        self._session.add(row)
        self._session.flush()
        log.info("feedback: сессия %s, жалоба #%s на рецепт %s", session_id[:8], row.id, recipe_id)
        return RecipeReport(
            id=row.id, recipe_id=recipe_id, recipe_title=title, text=text,
            status="new", created_at=datetime.now(UTC),
        )

    def list_reports(self, limit: int | None = None) -> list[RecipeReport]:
        """Жалобы на состав: новые сверху; заголовок — из актуального рецепта."""
        stmt = select(RecipeReportRow).order_by(
            RecipeReportRow.created_at.desc(), RecipeReportRow.id.desc(),
        )
        if limit is not None:
            stmt = stmt.limit(limit)
        rows = self._session.scalars(stmt).all()
        titles: dict[int, str] = {}
        reports: list[RecipeReport] = []
        for row in rows:
            try:
                document = json.loads(row.document_json)
            except (ValueError, TypeError):
                document = {}
            text = str(document.get("text", "")) if isinstance(document, dict) else ""
            stored_title = str(document.get("recipe_title", "")) if isinstance(document, dict) else ""
            if row.recipe_id not in titles:
                recipe_row = self._session.get(RecipeRow, row.recipe_id)
                titles[row.recipe_id] = (
                    _recipe_title(recipe_row) if recipe_row is not None else stored_title
                ) or f"Рецепт #{row.recipe_id}"
            reports.append(RecipeReport(
                id=row.id,
                recipe_id=row.recipe_id,
                recipe_title=titles[row.recipe_id],
                text=text,
                status=row.status,
                created_at=_parse_moment(row.created_at),
            ))
        return reports

    def reports_count(self) -> int:
        """Всего жалоб на состав (для пометки в админ-разделе)."""
        return int(self._session.scalar(
            select(func.count()).select_from(RecipeReportRow)
        ) or 0)


def _recipe_title(row: RecipeRow) -> str:
    try:
        document = json.loads(row.document_json)
    except (ValueError, TypeError):
        return f"Рецепт #{row.id}"
    title = document.get("title_ru") if isinstance(document, dict) else None
    return str(title) if title else f"Рецепт #{row.id}"


def _parse_moment(value: str) -> datetime:
    try:
        moment = datetime.fromisoformat(value)
    except ValueError:
        return datetime.now(UTC)
    return moment if moment.tzinfo is not None else moment.replace(tzinfo=UTC)
