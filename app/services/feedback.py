"""Локальные оценки «нравится / не нравится» без авторизации.

Сессия — случайный cookie-id; оценки лежат в SQLite на этой машине.
Дизлайк исключает рецепт из подбора, лайк повышает его приоритет.
"""
from __future__ import annotations

from datetime import UTC, datetime
from typing import Literal, cast

from sqlalchemy import delete, func, select
from sqlalchemy.orm import Session

from app.db.models import RecipeFeedbackRow, RecipeRow
from app.log import get_logger

log = get_logger(__name__)

Verdict = Literal["like", "dislike"]


class FeedbackService:
    def __init__(self, session: Session) -> None:
        self._session = session

    def set_verdict(self, session_id: str, recipe_id: int, verdict: Verdict) -> None:
        """Сохранить оценку; повторная заменяет прежнюю."""
        row = self._session.get(RecipeFeedbackRow, (session_id, recipe_id))
        recipe = self._session.get(RecipeRow, recipe_id)
        if recipe is None or recipe.status == "hidden":
            raise LookupError(f"рецепт #{recipe_id} не найден")
        now = datetime.now(UTC).isoformat()
        if row is None:
            self._session.add(RecipeFeedbackRow(
                session_id=session_id, recipe_id=recipe_id,
                verdict=verdict, updated_at=now,
            ))
        else:
            row.verdict = verdict
            row.updated_at = now
        self._session.flush()
        log.info("feedback: сессия %s, рецепт %s -> %s", session_id[:8], recipe_id, verdict)

    def verdicts(self, session_id: str) -> dict[int, Verdict]:
        rows = self._session.scalars(
            select(RecipeFeedbackRow).where(RecipeFeedbackRow.session_id == session_id)
        ).all()
        return {row.recipe_id: cast(Verdict, row.verdict) for row in rows}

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

    def remove_verdict(self, session_id: str, recipe_id: int) -> bool:
        """Убрать оценку рецепта из истории сессии."""
        row = self._session.get(RecipeFeedbackRow, (session_id, recipe_id))
        if row is None:
            return False
        self._session.delete(row)
        self._session.flush()
        log.info("feedback: сессия %s, рецепт %s — оценка убрана", session_id[:8], recipe_id)
        return True
