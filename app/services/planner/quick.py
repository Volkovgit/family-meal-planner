"""Быстрый поток меню (спека 2026-12-07-simple-menu-flow): техника не спрашивается,
порции расширяются до 3.

Сервис собирает анкету недели из простого ответа «кто ест / что нельзя / сколько
дней», расширяет допустимые порции рецептов до трёх и запускает обычный подбор
(`generate`) без цен. Результат сразу сохраняется: `ready` — принимается,
черновик — кладётся как draft. Старые страницы и ценовой поток не затрагиваются.
"""
from __future__ import annotations

import threading
from dataclasses import dataclass
from datetime import date, datetime, timedelta
from decimal import Decimal
from typing import Literal
from zoneinfo import ZoneInfo

from sqlalchemy.orm import Session

from app.log import get_logger
from app.services.allergens import normalize_allergens, unresolved_allergens
from app.services.contracts import (
    FEEDBACK_SLOTS,
    FeedbackScope,
    FeedbackSlot,
    Ingredient,
    Member,
    MenuPeriod,
    MenuRequest,
    PlanResult,
    PortionRules,
    Recipe,
    ScaleRules,
    Tool,
)
from app.services.diets import parse_diet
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
_RELAXED_NO_REPEAT_DAYS = 2
_QUICK_MIN_SERVING = Decimal("0.25")
_QUICK_STEP = Decimal("0.25")
_QUICK_SCALE_MIN = Decimal("0.25")
_QUICK_SCALE_MAX = Decimal("8")
_ZERO = Decimal(0)
# Запись результата короткая и сериализуется в процессе: два одновременных
# POST /start не должны ловить SQLITE_BUSY при сохранении анкеты и плана.
_PERSIST_LOCK = threading.Lock()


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
    meals_per_day: int = 3,
    snacks_per_day: int = 0,
    snack_max_kcal: Decimal | None = None,
    allergen_exclusions: list[str] | None = None,
    budget_mode: str = "any",
    max_total_min: int | None = None,
    difficulty: str | None = None,
    cook_servings: int | None = None,
    exclude_spicy: bool = False,
    prefer_light: bool = False,
    avoid_oven: bool = False,
    cook_two_days: bool = False,
    relax_no_repeat: bool = False,
) -> QuickGeneration:
    """Подобрать и сохранить меню простого потока.

    Техника не спрашивается: доступно всё оборудование из справочника.
    Ограничения профиля семьи (исключённые продукты, аллергены, диета)
    действуют вместе с выбранными в форме; аллергены нормализуются в коды
    справочника, диета — к тегу каталога (`diets.parse_diet`: «вегетарианская»
    → `vegetarian`, веган подходит вегетарианцу). Диета по дням контрактом не
    поддерживается: каталог она не блокирует, а пользователь получает
    предупреждение в `diagnostics["diet_warning"]` (P1-05).
    `budget_mode="economy"` включает эвристический отбор недорогих блюд без
    расчёта цен (P2-01, см. `affordability`).

    P2-02: расширенная анкета. `max_total_min`, `difficulty` (допустимый
    максимум сложности) и `cook_servings` — мягкие предпочтения отбора
    кандидатов (см. `preferences`, `search._prefer_candidates`), они не
    блокируют генерацию. `exclude_spicy` («Детское»: без острых блюд) и
    `avoid_oven` («Без духовки») — явные ограничения фильтра; `prefer_light`
    («ПП») — мягкое предпочтение лёгких блюд.

    P2-03: `cook_two_days=True` — «готовить на два дня»: обед, ужин и
    дополнительные приёмы/перекусы дня N+1 повторяют день N (завтрак каждый
    день свой), это намеренный повтор — из окна `repeat_window` исключён и
    не участвует в проверке повторов; порции и ингредиенты повтора
    пересчитываются по канону рецепта (`two_days.duplicate_two_days`).

    `relax_no_repeat=True` для простого потока: пользователь не видит окно
    повторов, поэтому если меню не готово при окне из профиля (> 2 дней),
    генерация повторяется с окном 2 дня; снимок анкеты сохраняет фактически
    использованное значение. По умолчанию поведение прежнее.

    Анкета недели сохраняется (или перезаписывается) после расчёта, перед
    записью плана: долгий поиск не держит write-транзакцию SQLite, а два
    одновременных запроса не ловят `database is locked`. Read-транзакция
    сбрасывается перед короткой фазой записи под `_PERSIST_LOCK`.
    Возвращает результат и id сохранённого плана (или черновика);
    `invalid_request` даёт `plan_id=None`.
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
    def build_request(max_repeat_days: int | None = None) -> MenuRequest:
        return _build_request(
            profiles, week_key=week_key, period=period, members=members,
            excluded_ingredient_ids=excluded_ingredient_ids,
            available_tool_ids=available_tool_ids,
            liked_recipe_ids=liked, disliked_recipe_ids=disliked,
            liked_recipe_ids_by_slot=liked_by_slot,
            disliked_recipe_ids_by_slot=disliked_by_slot,
            meals_per_day=meals_per_day, snacks_per_day=snacks_per_day,
            snack_max_kcal=snack_max_kcal,
            allergen_exclusions=allergen_exclusions,
            budget_mode=budget_mode,
            max_total_min=max_total_min,
            difficulty=difficulty,
            cook_servings=cook_servings,
            exclude_spicy=exclude_spicy,
            prefer_light=prefer_light,
            avoid_oven=avoid_oven,
            cook_two_days=cook_two_days,
            max_repeat_days=max_repeat_days,
        )

    request = build_request()
    unknown_allergens = unresolved_allergens(request.allergen_exclusions)
    # P1-05: диета из профиля после нормализации (`base.diet` в `_build_request`
    # сохраняет только тег); диета по дням теряет исходную строку — поэтому
    # предупреждение берём из профиля, а не из нормализованного снимка.
    profile_view = profiles.get_profile()
    raw_diet = (
        profile_view.diet if profile_view is not None and profile_view.diet
        else request.diet
    )
    diet_spec = parse_diet(raw_diet)
    if diet_spec.by_day and raw_diet is not None:
        # В снимок диета по дням не попадает (иначе фильтр заблокировал бы
        # каталог молча) — честно предупреждаем пользователя.
        log.info("быстрое меню: диета по дням из профиля %r не применяется", raw_diet)
    diet_warning = diet_spec.warning()
    recipes = quick_recipes(catalog.list_recipes(status="approved"))
    ingredients = {ingredient.id: ingredient for ingredient in catalog.list_ingredients()}
    tools = {tool.id: tool for tool in catalog.list_tools()}
    planner = PlannerService(session)
    # Простой поток не опирается на историю прошлых меню: повторная генерация
    # на те же даты (например, 7 дней, затем 31 день) должна быть достижима.
    # Запрет повторов действует только внутри самого периода (`no_repeat_days`).
    result = _generate_once(
        request=request, recipes=recipes, ingredients=ingredients, tools=tools,
    )
    if (
        relax_no_repeat
        and request.no_repeat_days > _RELAXED_NO_REPEAT_DAYS
        and (result.status != "ready" or result.plan is None)
    ):
        log.info(
            "быстрое меню: при окне повторов %s дн. меню не готово (%s), "
            "повторяю с окном %s дн.",
            request.no_repeat_days, result.status, _RELAXED_NO_REPEAT_DAYS,
        )
        request = build_request(max_repeat_days=_RELAXED_NO_REPEAT_DAYS)
        result = _generate_once(
            request=request, recipes=recipes, ingredients=ingredients, tools=tools,
        )
    # В простом потоке период и его меню самодостаточны: повторной проверки по
    # истории прошлых меню при сохранении не нужно (иначе принятие падает на
    # «рецепт повторяется раньше 4 дней», хотя поиск шёл без истории).
    result.diagnostics["skip_repeat_check"] = "1"
    result.diagnostics["budget_mode"] = request.budget_mode
    if request.cook_two_days:
        result.diagnostics["cook_two_days"] = "1"
    if unknown_allergens:
        result.diagnostics["unresolved_allergens"] = ",".join(unknown_allergens)
        log.warning("быстрое меню: нераспознанные аллергены %s", unknown_allergens)
    # P1-05: честный отказ от диеты по дням и подсказка для неизвестной строки:
    # предупреждение показывается пользователю, а не теряется молча.
    if diet_warning is not None:
        result.diagnostics["diet_warning"] = diet_warning
        log.warning("быстрое меню: диета %r — %s", raw_diet, diet_warning)
    # Долгий расчёт завершён; отпускаем read-снимок SQLite до короткой записи,
    # чтобы за это время чужие коммиты не давали SQLITE_BUSY_SNAPSHOT.
    if not session.new and not session.dirty and not session.deleted:
        session.commit()
    with _PERSIST_LOCK:
        stored = profiles.get_week_request(week_key)
        version = profiles.save_week_request(
            request, expected_version=stored[1] if stored is not None else None,
        )
        result.diagnostics["request_version"] = str(version)
        plan_id = _persist(planner, result, version)
    log.info(
        "быстрое меню: неделя %s, статус %s, план %s",
        week_key, result.status, plan_id,
    )
    return QuickGeneration(result=result, plan_id=plan_id)


def _generate_once(
    *, request: MenuRequest, recipes: list[Recipe],
    ingredients: dict[int, Ingredient], tools: dict[str, Tool],
) -> PlanResult:
    """Один прогон поиска меню для быстрого потока."""
    # Пул кандидатов на приём должен покрывать всё окно повторов: один рецепт
    # нельзя повторять раньше `no_repeat_days`, а роли делят рецепты (особенно
    # обед/ужин и перекусы). Иначе top-N по весу могут совпасть для ролей и
    # поиск упрётся в запрет повторов, даже когда в каталоге хватает блюд.
    slots_per_day = request.slots_per_day
    extra_slots = max(0, slots_per_day - 3)
    max_candidates = max(
        QUICK_CANDIDATES_PER_MEAL, request.no_repeat_days * slots_per_day,
    )
    return generate(
        request=request,
        recipes=recipes,
        ingredients=ingredients,
        prices=None,
        history_recipe_ids={},
        deadline_s=_QUICK_DEADLINE_S,
        beam_width=QUICK_BEAM_WIDTH + extra_slots * 2,
        max_candidates_per_meal=max_candidates,
        tools=tools,
    )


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
    meals_per_day: int = 3,
    snacks_per_day: int = 0,
    snack_max_kcal: Decimal | None = None,
    allergen_exclusions: list[str] | None = None,
    budget_mode: str = "any",
    max_total_min: int | None = None,
    difficulty: str | None = None,
    cook_servings: int | None = None,
    exclude_spicy: bool = False,
    prefer_light: bool = False,
    avoid_oven: bool = False,
    cook_two_days: bool = False,
    max_repeat_days: int | None = None,
) -> MenuRequest:
    """Анкета недели поверх профиля или с нуля, если профиля нет.

    Ограничения профиля не теряются: исключённые продукты и аллергены
    объединяются с выбранными в форме, диета и «не люблю» берутся из
    профиля. Аллергены нормализуются в коды справочника; нераспознанные
    значения остаются строками, чтобы фильтр не принял их за «пусто».
    `budget_mode` ("any"/"economy") сохраняется в снимке запроса: при повторной
    генерации режим «эконом» учитывается снова.

    P2-02: расширенные необязательные поля анкеты (`max_total_min`,
    `difficulty`, `cook_servings`, `exclude_spicy`, `prefer_light`,
    `avoid_oven`) сохраняются в снимке запроса. Пустые/дефолтные значения
    дают ровно прежнюю анкету (совместимость сохранённых снапшотов).
    P2-03: `cook_two_days` («готовить на два дня») тоже сохраняется в снимке;
    без флага анкета и генерация прежние.
    `max_repeat_days` ограничивает окно повторов сверху (для fallback простого
    потока): в снимок попадает фактически использованное значение.
    """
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
    combined_excluded = sorted(
        set(base.excluded_ingredient_ids) | set(excluded_ingredient_ids)
    )
    combined_allergens = normalize_allergens([
        *base.allergen_exclusions,
        *(allergen_exclusions or []),
    ])
    # P1-05: диета из профиля нормализуется к тегу каталога («вегетарианская»
    # → `vegetarian`). Диета по дням не поддерживается контрактом: снимок её
    # не блокирует (фильтр видит `parse_diet(...).active == False`), а
    # предупреждение пользователю добавляет `generate_quick_menu`.
    diet_value = parse_diet(base.diet).value
    updates: dict[str, object] = {
        "members": members,
        "meals_per_day": meals_per_day,
        "snacks_per_day": snacks_per_day,
        "snack_max_kcal": snack_max_kcal,
        "excluded_ingredient_ids": combined_excluded,
        "menu_excluded_ingredient_ids": [],
        "desired_ingredient_ids": [],
        "allergen_exclusions": combined_allergens,
        "diet": diet_value,
        "liked_recipe_ids": list(liked_recipe_ids or []),
        "disliked_recipe_ids": list(disliked_recipe_ids or []),
        "liked_recipe_ids_by_slot": {
            slot: list(ids) for slot, ids in (liked_recipe_ids_by_slot or {}).items()
        },
        "disliked_recipe_ids_by_slot": {
            slot: list(ids) for slot, ids in (disliked_recipe_ids_by_slot or {}).items()
        },
        "restrictions_answered": True,
        "tools_answered": True,
        "available_tool_ids": list(available_tool_ids),
        "budget_kopecks": None,
        "budget_mode": budget_mode if budget_mode in {"any", "economy"} else "any",
        "max_total_min": max_total_min,
        "difficulty": difficulty if difficulty in {"easy", "medium", "hard"} else None,
        "cook_servings": cook_servings,
        "exclude_spicy": exclude_spicy,
        "prefer_light": prefer_light,
        "avoid_oven": avoid_oven,
        "cook_two_days": cook_two_days,
        "no_repeat_days": (
            min(base.no_repeat_days, max_repeat_days)
            if max_repeat_days is not None else base.no_repeat_days
        ),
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
