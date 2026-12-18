"""Страница «Сегодня»: что готовить сегодня и отметки «приготовлено» (P2-08).

Сервис читает активный принятый `MenuPlan`, находит в нём день, совпадающий
с нужной датой (по умолчанию — сегодняшняя дата в `Europe/Moscow`), и
собирает блюда дня с порциями. Отметки «приготовлено» хранятся в отдельной
таблице-конверте `cooked_marks` (`schema_version=1` в `document_json`) и
снимок `MenuPlan` не меняют: повторная отметка того же слота той же сессией
идемпотентна (обновляет момент готовки, дубль не создаётся).
"""
from __future__ import annotations

import json
from dataclasses import dataclass
from datetime import UTC, date, datetime
from decimal import Decimal
from typing import cast
from zoneinfo import ZoneInfo

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.db.models import CookedMarkRow, PlanRow, RecipeRow
from app.errors import BadInputError
from app.log import get_logger
from app.services.contracts import (
    MEAL_LABELS,
    Meal,
    MenuEntry,
    MenuPlan,
    Portion,
    Recipe,
    RecipeSnapshot,
)

log = get_logger(__name__)

MOSCOW_TZ = ZoneInfo("Europe/Moscow")
COOKED_SCHEMA_VERSION = 1
SlotKey = tuple[int, Meal, int]
PlanState = str  # "day" | "no_plan" | "before" | "after"


@dataclass(frozen=True)
class TodayPortion:
    """Порция одного участника в блюде дня."""

    member_id: str
    label: str
    servings: Decimal
    weight_g: Decimal | None
    kcal: Decimal | None


@dataclass(frozen=True)
class TodayDish:
    """Одно блюдо сегодняшнего дня: слот, рецепт из снапшота и порции."""

    day: int
    meal: Meal
    slot_index: int
    slot_label: str
    entry: MenuEntry
    recipe: Recipe | None
    portions: tuple[TodayPortion, ...]
    cooked: bool
    cooked_at: datetime | None


@dataclass(frozen=True)
class TodayView:
    """Готовое представление страницы «Сегодня» для шаблона и тестов."""

    today: date
    plan_id: int | None
    plan: MenuPlan | None
    week: str | None
    day_index: int | None
    dishes: tuple[TodayDish, ...]
    state: PlanState
    start_date: date | None = None
    end_date: date | None = None


def today_in_moscow() -> date:
    """Сегодняшняя дата по московскому времени (для отображения и расчёта дня)."""
    return datetime.now(MOSCOW_TZ).date()


def parse_today(value: str | None) -> date | None:
    """Безопасно разобрать `?date=YYYY-MM-DD`; пустое или кривое значение — None."""
    if value is None:
        return None
    raw = value.strip()
    if len(raw) != 10:
        return None
    try:
        return date.fromisoformat(raw)
    except ValueError:
        return None


class CookingService:
    """Активный план на сегодня и отметки «приготовлено» (P2-08)."""

    def __init__(self, session: Session) -> None:
        self._session = session

    # ------------------------------------------------------- активный план

    def active_plan(self) -> tuple[int, MenuPlan] | None:
        """Принятый активный план и его id (или None).

        Уникальность активного плана гарантируется только в пределах
        `week_request_id`, поэтому при нескольких строках `is_active=1`
        берём самый свежий принятый `MenuPlan`, а не падаем.
        """
        rows = self._session.scalars(
            select(PlanRow).where(PlanRow.is_active == 1).order_by(
                PlanRow.created_at.desc(), PlanRow.revision.desc(), PlanRow.id.desc(),
            ),
        ).all()
        for row in rows:
            document = self._load_plan(row)
            if document is not None:
                return row.id, document
        return None

    def _load_plan(self, row: PlanRow) -> MenuPlan | None:
        try:
            kind = json.loads(row.snapshot_json).get("kind")
        except (ValueError, TypeError, AttributeError):
            return None
        if kind != "plan":
            return None
        try:
            return MenuPlan.model_validate_json(row.snapshot_json)
        except ValueError:
            log.warning("cooking: активный план #%s не читается как MenuPlan", row.id)
            return None

    def today(self, when: date | None = None, session_id: str | None = None) -> TodayView:
        """Представление «Сегодня» на дату `when` (по умолчанию — сегодня по МСК)."""
        target = when or today_in_moscow()
        active = self.active_plan()
        if active is None:
            return TodayView(
                today=target, plan_id=None, plan=None, week=None, day_index=None,
                dishes=(), state="no_plan",
            )
        plan_id, plan = active
        request = plan.request_snapshot
        day_index = (target - request.start_date).days
        if day_index < 0:
            return TodayView(
                today=target, plan_id=plan_id, plan=plan, week=request.week_key,
                day_index=None, dishes=(), state="before",
                start_date=request.start_date, end_date=request.end_date,
            )
        if day_index >= request.duration_days:
            return TodayView(
                today=target, plan_id=plan_id, plan=plan, week=request.week_key,
                day_index=None, dishes=(), state="after",
                start_date=request.start_date, end_date=request.end_date,
            )
        marks = self.marks_for_plan(plan_id, session_id) if session_id is not None else {}
        dishes = self._day_dishes(plan, day_index, marks)
        return TodayView(
            today=target, plan_id=plan_id, plan=plan, week=request.week_key,
            day_index=day_index, dishes=dishes, state="day",
            start_date=request.start_date, end_date=request.end_date,
        )

    def _day_dishes(
        self, plan: MenuPlan, day: int, marks: dict[SlotKey, datetime],
    ) -> tuple[TodayDish, ...]:
        request = plan.request_snapshot
        members = {member.id: member for member in request.members}
        snapshots: dict[int, RecipeSnapshot] = {
            snapshot.recipe.id: snapshot for snapshot in plan.recipe_snapshots
        }
        by_slot: dict[SlotKey, MenuEntry] = {
            (entry.day, entry.meal, entry.slot_index): entry for entry in plan.entries
        }
        dishes: list[TodayDish] = []
        for meal, slot_index in request.slot_specs():
            entry = by_slot.get((day, meal, slot_index))
            if entry is None:
                continue
            snapshot = snapshots.get(entry.recipe_id) if entry.recipe_id is not None else None
            portions = [
                TodayPortion(
                    member_id=portion.member_id,
                    label=(
                        members[portion.member_id].label
                        if portion.member_id in members else portion.member_id
                    ),
                    servings=portion.servings,
                    weight_g=portion.weight_g,
                    kcal=_portion_kcal(portion),
                )
                for portion in (entry.portions or [])
            ]
            key: SlotKey = (day, meal, slot_index)
            dishes.append(TodayDish(
                day=day, meal=meal, slot_index=slot_index,
                slot_label=request.slot_label(meal, slot_index),
                entry=entry,
                recipe=snapshot.recipe if snapshot is not None else None,
                portions=tuple(portions),
                cooked=key in marks,
                cooked_at=marks.get(key),
            ))
        return tuple(dishes)

    def recipe_titles(self, plan: MenuPlan) -> dict[int, str]:
        """Названия блюд: из снапшота плана, для отсутствующих — из каталога."""
        titles: dict[int, str] = {
            snapshot.recipe.id: snapshot.recipe.title_ru
            for snapshot in plan.recipe_snapshots
        }
        missing = {
            entry.recipe_id for entry in plan.entries
            if entry.recipe_id is not None and entry.recipe_id not in titles
        }
        for recipe_id in sorted(missing):
            row = self._session.get(RecipeRow, recipe_id)
            if row is not None:
                titles[recipe_id] = _recipe_title(row)
        return titles

    # -------------------------------------------------------- отметки готовки

    def marks_for_plan(self, plan_id: int, session_id: str) -> dict[SlotKey, datetime]:
        """Отметки «приготовлено» сессии для плана: слот → момент готовки."""
        rows = self._session.scalars(
            select(CookedMarkRow).where(
                CookedMarkRow.plan_id == plan_id,
                CookedMarkRow.session_id == session_id,
            ),
        ).all()
        return {
            (row.day, cast(Meal, row.meal), row.slot_index): _parse_moment(row.cooked_at)
            for row in rows
        }

    def set_cooked(
        self, plan_id: int, day: int, meal: str, slot_index: int, session_id: str,
        *, cooked: bool = True,
    ) -> None:
        """Отметить слот «приготовлено» (или снять отметку при `cooked=False`).

        Повторный вызов с `cooked=True` идемпотентен: строка та же, момент
        готовки обновляется. Слот должен существовать в принятом `MenuPlan`;
        черновик и архивная ревизия отметки не принимают.
        """
        plan = self._plan_for_marking(plan_id)
        request = plan.request_snapshot
        if not 0 <= day < request.duration_days:
            raise BadInputError("День меню вне периода")
        if meal not in MEAL_LABELS:
            raise BadInputError("Неизвестный приём пищи")
        slot_meal = meal
        if (slot_meal, slot_index) not in request.slot_specs():
            raise BadInputError("Такого приёма пищи нет в меню")
        entry = next(
            (
                item for item in plan.entries
                if item.day == day and item.meal == slot_meal and item.slot_index == slot_index
            ),
            None,
        )
        if entry is None:
            raise LookupError("Приём пищи не найден в плане")
        existing = self._session.scalar(
            select(CookedMarkRow).where(
                CookedMarkRow.plan_id == plan_id,
                CookedMarkRow.day == day,
                CookedMarkRow.meal == slot_meal,
                CookedMarkRow.slot_index == slot_index,
                CookedMarkRow.session_id == session_id,
            ),
        )
        if not cooked:
            if existing is not None:
                self._session.delete(existing)
                self._session.flush()
                log.info(
                    "cooking: снята отметка плана %s, день %s, %s:%s",
                    plan_id, day, slot_meal, slot_index,
                )
            return
        now = datetime.now(UTC).isoformat()
        payload = json.dumps({
            "schema_version": COOKED_SCHEMA_VERSION,
            "session_id": session_id,
            "recipe_id": entry.recipe_id,
            "slot_label": request.slot_label(slot_meal, slot_index),
            "cooked_at": now,
        }, ensure_ascii=False)
        if existing is None:
            self._session.add(CookedMarkRow(
                plan_id=plan_id, day=day, meal=slot_meal, slot_index=slot_index,
                session_id=session_id, cooked_at=now, document_json=payload,
            ))
        else:
            existing.cooked_at = now
            existing.document_json = payload
        self._session.flush()
        log.info(
            "cooking: приготовлено план %s, день %s, %s:%s",
            plan_id, day, slot_meal, slot_index,
        )

    def _plan_for_marking(self, plan_id: int) -> MenuPlan:
        row = self._session.get(PlanRow, plan_id)
        if row is None:
            raise LookupError(f"меню #{plan_id} не найдено")
        if row.state != "accepted":
            raise BadInputError("Отметить «приготовлено» можно только в принятом меню")
        try:
            return MenuPlan.model_validate_json(row.snapshot_json)
        except ValueError as exc:
            raise BadInputError("Меню недоступно для отметки") from exc


def _portion_kcal(portion: Portion) -> Decimal | None:
    return portion.nutrients.kcal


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
