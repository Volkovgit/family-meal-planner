"""Статистика использования рецептов: журнал recipe_usage.

Событие — рецепт вошёл в принятый план. Запись идемпотентна по паре
(plan_id, recipe_id); агрегаты считаются одним запросом.
"""
from __future__ import annotations

from dataclasses import dataclass, field
from datetime import UTC, datetime
from decimal import Decimal

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.db.models import RecipeUsageRow
from app.log import get_logger
from app.services.contracts import MenuPlan

log = get_logger(__name__)


@dataclass(frozen=True)
class RecipeUsageStat:
    recipe_id: int
    times_used: int
    last_used_at: str | None
    weeks: list[str] = field(default_factory=list)


class RecipeUsageService:
    """Запись и чтение журнала использования рецептов."""

    def __init__(self, session: Session) -> None:
        self._session = session

    def record(self, plan_id: int, plan: MenuPlan) -> int:
        """Записать события плана. Возвращает число новых строк (0 — уже было)."""
        servings: dict[int, Decimal] = {}
        for entry in plan.entries:
            if entry.recipe_id is None:
                continue
            cooked = entry.cooked_servings if entry.cooked_servings is not None else Decimal("0")
            servings[entry.recipe_id] = servings.get(entry.recipe_id, Decimal("0")) + cooked
        if not servings:
            return 0
        existing = set(self._session.scalars(
            select(RecipeUsageRow.recipe_id).where(RecipeUsageRow.plan_id == plan_id)
        ))
        now = datetime.now(UTC).isoformat()
        inserted = 0
        for recipe_id, amount in sorted(servings.items()):
            if recipe_id in existing:
                continue
            self._session.add(RecipeUsageRow(
                id=None, recipe_id=recipe_id, plan_id=plan_id,
                week_key=plan.week_key, used_at=now, servings=str(amount),
            ))
            inserted += 1
        if inserted:
            log.info("usage: plan=%s, новых событий %d", plan_id, inserted)
        return inserted

    def stats(self) -> dict[int, RecipeUsageStat]:
        """Агрегаты по рецепту: сколько планов, последнее использование, недели."""
        rows = self._session.scalars(
            select(RecipeUsageRow).order_by(RecipeUsageRow.recipe_id,
                                           RecipeUsageRow.used_at)
        ).all()
        grouped: dict[int, list[RecipeUsageRow]] = {}
        for row in rows:
            grouped.setdefault(row.recipe_id, []).append(row)
        result: dict[int, RecipeUsageStat] = {}
        for recipe_id, items in grouped.items():
            weeks: list[str] = []
            for item in items:
                if item.week_key not in weeks:
                    weeks.append(item.week_key)
            result[recipe_id] = RecipeUsageStat(
                recipe_id=recipe_id,
                times_used=len(items),
                last_used_at=items[-1].used_at,
                weeks=sorted(weeks),
            )
        return result
