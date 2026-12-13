"""Быстрый поток меню (спека 2026-12-07-simple-menu-flow): техника не спрашивается,
порции расширяются до 3.

Сервис собирает анкету недели из простого ответа «кто ест / что нельзя / сколько
дней», расширяет допустимые порции рецептов до трёх и запускает обычный подбор
(`generate`) без цен. Результат сразу сохраняется: `ready` — принимается,
черновик — кладётся как draft. Старые страницы и ценовой поток не затрагиваются.
"""
from __future__ import annotations

from dataclasses import dataclass
from datetime import date, datetime, timedelta
from decimal import Decimal
from typing import Literal
from zoneinfo import ZoneInfo

from sqlalchemy.orm import Session

from app.log import get_logger
from app.services.contracts import (
    FEEDBACK_SLOTS,
    FeedbackScope,
    FeedbackSlot,
    Member,
    MenuPeriod,
    MenuRequest,
    PlanResult,
    PortionRules,
    Recipe,
    ScaleRules,
)
from app.services.feedback import FeedbackService, Verdict
from app.services.planner.search import generate
from app.services.planner.service import PlannerService
from app.services.profile.service import ProfileService
from app.services.recipes.service import CatalogService
from app.services.recipes.tool_kinds import EQUIPMENT, tool_kind

log = get_logger(__name__)

MAX_QUICK_SERVINGS: Decimal = Decimal("3")
QUICK_BEAM_WIDTH: int = 8
QUICK_CANDIDATES_PER_MEAL: int = 8
_QUICK_DEADLINE_S = 240.0
_QUICK_MIN_SERVING = Decimal("0.25")
_QUICK_STEP = Decimal("0.25")
_QUICK_SCALE_MIN = Decimal("0.25")
_QUICK_SCALE_MAX = Decimal("8")
_ZERO = Decimal(0)


@dataclass(frozen=True)
class QuickGeneration:
    result: PlanResult
    plan_id: int | None


def quick_recipes(recipes: list[Recipe]) -> list[Recipe]:
    """Копии рецептов с расширенными до трёх порциями.

    Исходный объект не меняется: порции и масштаб выставляются на новой
    копии (`model_copy`). Собственный максимум рецепта выше трёх сохраняется.
    """
    extended: list[Recipe] = []
    for recipe in recipes:
        previous_max = recipe.portion_rules.max if recipe.portion_rules is not None else _ZERO
        extended.append(recipe.model_copy(update={
            "portion_rules": PortionRules(
                min=_QUICK_MIN_SERVING,
                max=max(previous_max, MAX_QUICK_SERVINGS),
                step=_QUICK_STEP,
            ),
            "scale_rules": ScaleRules(
                scalable=True, min=_QUICK_SCALE_MIN, max=_QUICK_SCALE_MAX,
            ),
        }))
    return extended


def generate_quick_menu(
    session: Session, *,
    members: list[Member],
    excluded_ingredient_ids: list[int],
    duration_days: Literal[7, 31],
    start_date: date | None = None,
    session_id: str | None = None,
    snacks_per_day: int = 0,
) -> QuickGeneration:
    """Подобрать и сохранить меню простого потока.

    Техника не спрашивается: доступно всё оборудование из справочника.
    Анкета недели сохраняется (или перезаписывается) перед расчётом, поэтому
    `save_plan`/`save_draft` получают актуальную версию. Возвращает результат
    и id сохранённого плана (или черновика); `invalid_request` даёт `plan_id=None`.
    """
    start = start_date or datetime.now(ZoneInfo("Europe/Moscow")).date()
    period = MenuPeriod(start_date=start, duration_days=duration_days)
    week_key = period.key
    catalog = CatalogService(session)
    available_tool_ids = sorted(
        tool.id for tool in catalog.list_tools() if tool_kind(tool.id) == EQUIPMENT
    )
    profiles = ProfileService(session)
    scoped = (
        FeedbackService(session).scoped_verdicts(session_id) if session_id else {}
    )
    liked_by_slot, disliked_by_slot = _effective_feedback(scoped)
    any_verdicts = {
        recipe_id: verdict
        for (recipe_id, scope), verdict in scoped.items() if scope == "any"
    }
    liked = sorted(recipe_id for recipe_id, verdict in any_verdicts.items() if verdict == "like")
    disliked = sorted(
        recipe_id for recipe_id, verdict in any_verdicts.items() if verdict == "dislike"
    )
    request = _build_request(
        profiles, week_key=week_key, period=period, members=members,
        excluded_ingredient_ids=excluded_ingredient_ids,
        available_tool_ids=available_tool_ids,
        liked_recipe_ids=liked, disliked_recipe_ids=disliked,
        liked_recipe_ids_by_slot=liked_by_slot,
        disliked_recipe_ids_by_slot=disliked_by_slot,
        snacks_per_day=snacks_per_day,
    )
    stored = profiles.get_week_request(week_key)
    version = profiles.save_week_request(
        request, expected_version=stored[1] if stored is not None else None,
    )
    recipes = quick_recipes(catalog.list_recipes(status="approved"))
    ingredients = {ingredient.id: ingredient for ingredient in catalog.list_ingredients()}
    tools = {tool.id: tool for tool in catalog.list_tools()}
    planner = PlannerService(session)
    # Простой поток не опирается на историю прошлых меню: повторная генерация
    # на те же даты (например, 7 дней, затем 31 день) должна быть достижима.
    # Запрет повторов действует только внутри самого периода (`no_repeat_days`).
    result = generate(
        request=request,
        recipes=recipes,
        ingredients=ingredients,
        prices=None,
        history_recipe_ids={},
        deadline_s=_QUICK_DEADLINE_S,
        beam_width=QUICK_BEAM_WIDTH,
        max_candidates_per_meal=QUICK_CANDIDATES_PER_MEAL,
        tools=tools,
    )
    result.diagnostics["request_version"] = str(version)
    # В простом потоке период и его меню самодостаточны: повторной проверки по
    # истории прошлых меню при сохранении не нужно (иначе принятие падает на
    # «рецепт повторяется раньше 4 дней», хотя поиск шёл без истории).
    result.diagnostics["skip_repeat_check"] = "1"
    plan_id = _persist(planner, result, version)
    log.info(
        "быстрое меню: неделя %s, статус %s, план %s",
        week_key, result.status, plan_id,
    )
    return QuickGeneration(result=result, plan_id=plan_id)


def _effective_feedback(
    scoped: dict[tuple[int, FeedbackScope], Verdict],
) -> tuple[dict[FeedbackSlot, list[int]], dict[FeedbackSlot, list[int]]]:
    """Действующие оценки каждого слота: `any` как база, слот перекрывает."""
    any_verdicts = {
        recipe_id: verdict
        for (recipe_id, scope), verdict in scoped.items() if scope == "any"
    }
    liked_by_slot: dict[FeedbackSlot, list[int]] = {}
    disliked_by_slot: dict[FeedbackSlot, list[int]] = {}
    for slot in FEEDBACK_SLOTS:
        effective = dict(any_verdicts)
        effective.update({
            recipe_id: verdict
            for (recipe_id, scope), verdict in scoped.items() if scope == slot
        })
        liked_by_slot[slot] = sorted(
            recipe_id for recipe_id, verdict in effective.items() if verdict == "like"
        )
        disliked_by_slot[slot] = sorted(
            recipe_id for recipe_id, verdict in effective.items() if verdict == "dislike"
        )
    return liked_by_slot, disliked_by_slot


def _build_request(
    profiles: ProfileService, *,
    week_key: str,
    period: MenuPeriod,
    members: list[Member],
    excluded_ingredient_ids: list[int],
    available_tool_ids: list[str],
    liked_recipe_ids: list[int] | None = None,
    disliked_recipe_ids: list[int] | None = None,
    liked_recipe_ids_by_slot: dict[FeedbackSlot, list[int]] | None = None,
    disliked_recipe_ids_by_slot: dict[FeedbackSlot, list[int]] | None = None,
    snacks_per_day: int = 0,
) -> MenuRequest:
    """Анкета недели поверх профиля или с нуля, если профиля нет."""
    try:
        base = profiles.new_week_request(week_key=week_key)
    except ValueError:
        # Профиль не заполнен: собираем анкету из простого ответа и периода.
        base = MenuRequest(
            week_key=week_key,
            start_date=period.start_date,
            duration_days=period.duration_days,
            shopping_date=period.start_date - timedelta(days=1),
            members=members,
        )
    updates: dict[str, object] = {
        "members": members,
        "excluded_ingredient_ids": list(excluded_ingredient_ids),
        "menu_excluded_ingredient_ids": [],
        "desired_ingredient_ids": [],
        "allergen_exclusions": [],
        "diet": None,
        "liked_recipe_ids": list(liked_recipe_ids or []),
        "disliked_recipe_ids": list(disliked_recipe_ids or []),
        "liked_recipe_ids_by_slot": {
            slot: list(ids) for slot, ids in (liked_recipe_ids_by_slot or {}).items()
        },
         "disliked_recipe_ids_by_slot": {
            slot: list(ids) for slot, ids in (disliked_recipe_ids_by_slot or {}).items()
        },
        "snacks_per_day": snacks_per_day,
        "restrictions_answered": True,
        "tools_answered": True,
        "available_tool_ids": list(available_tool_ids),
        "budget_kopecks": None,
        "store_id": None,
        "on_hand": [],
        "wishes": [],
        "manual_wishes": [],
        "wishes_freeform": "",
        "unresolved_wishes": [],
    }
    payload = {**base.model_dump(), **updates}
    return MenuRequest.model_validate(payload)


def _persist(planner: PlannerService, result: PlanResult, version: int) -> int | None:
    """Принять ready-план, иначе сохранить черновик; без меню — None."""
    if result.status == "ready" and result.plan is not None:
        return planner.save_plan(result, expected_request_version=version)
    if result.plan is not None or result.draft is not None:
        return planner.save_draft(result, expected_request_version=version)
    return None
