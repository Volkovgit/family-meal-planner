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
from app.services.contracts import FeedbackScope, FeedbackSlot

log = get_logger(__name__)

Verdict = Literal["like", "dislike"]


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
