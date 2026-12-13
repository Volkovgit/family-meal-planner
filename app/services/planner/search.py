"""Поиск меню: фильтрация, beam search по 21/93 слотам, бюджетные фазы (07 §3).

Поиск не обещает оптимальности; no_solution_found не является
доказательством невозможности.
"""
from __future__ import annotations

import hashlib
import json
import random
import time
from collections import Counter
from dataclasses import dataclass, field
from datetime import UTC, datetime
from decimal import ROUND_CEILING, ROUND_FLOOR, Decimal
from typing import cast

from app.config import DEFAULTS, load_settings
from app.log import get_logger
from app.services.contracts import (
    SNACK_KCAL_SHARE_PCT,
    SNACK_MEAL,
    BasketQuote,
    BudgetSearchOutcome,
    CandidateSet,
    FeedbackSlot,
    Ingredient,
    Meal,
    MenuDraft,
    MenuEntry,
    MenuPlan,
    MenuRequest,
    PlanResult,
    PortionRules,
    PriceSnapshot,
    Provenance,
    QuotePolicy,
    Recipe,
    RecipeSnapshot,
    ScaleRules,
    ShoppingList,
    Tool,
    Unit,
    ValidationResult,
    WishExclude,
    WishIngredientMin,
    WishMustServe,
)
from app.services.planner.filtering import filter_recipes
from app.services.planner.portions import build_entry, portion_grid, scale_allowed
from app.services.planner.validate import unresolved_message, validate_menu
from app.services.recipes.tool_kinds import INVENTORY_TOOL_IDS
from app.services.shopping.quote import quote
from app.services.shopping.requirements import build_shopping_list, ingredient_needs
from app.text import days_word, meals_count_genitive

log = get_logger(__name__)

# Точная формулировка причины таймаута: по ней оркестратор (_evaluate)
# отличает прерванный по времени расчёт от честного «решения нет» (E2E-02).
TIMEOUT_REASON = "Время поиска истекло. Повторите расчёт; ограничения остаются без изменений."

_ZERO = Decimal(0)
# ширина сетки порций на приём: целевое ±(5 + 40/3)%, точную проверку
# даёт финальный validate_menu
_MEAL_BAND = (Decimal(5) + Decimal(40) / 3) / 100
_MAX_COMBOS = 96
_PENDING_CODES = {"price_missing", "price_stale", "home_unconfirmed", "ingredient_data_missing"}
_MEAL_LABELS = {"zavtrak": "завтрак", "obed": "обед", "uzhin": "ужин", "perekus": "перекус"}
EMPTY_CATALOG_REASON = (
    "В каталоге нет утверждённых рецептов — добавьте или утвердите их "
    "в каталоге (раздел «Рецепты»)."
)
_EXCLUSION_LABELS = {
    "not_approved": "рецепты не одобрены",
    "demo_recipe": "демонстрационные рецепты не участвуют в расчёте",
    "meal_mismatch": "другой приём пищи",
    "allergen": "аллергены",
    "excluded_ingredient": "исключённые продукты",
    "diet": "несовместимая диета",
    "tools_unknown": "не указана кухонная техника",
    "tool_missing": "нет нужной кухонной техники",
    "incomplete": "неполные данные рецептов",
    "composition_unknown": "не подтверждён состав ингредиентов",
    "unit_missing": "не хватает коэффициентов пересчёта единиц",
}


@dataclass(frozen=True)
class _RecipeCtx:
    recipe: Recipe
    kcal_pp: Decimal
    combos: list[tuple[Decimal, ...]]
    min_kcal: dict[str, Decimal]
    max_kcal: dict[str, Decimal]
    dislike_hit: bool
    static_score: float
    meal_deviation: Decimal


@dataclass
class _State:
    entries: list[MenuEntry] = field(default_factory=list)
    used_days: dict[int, list[int]] = field(default_factory=dict)
    day_kcal: list[dict[str, Decimal]] = field(default_factory=list)
    day_tags: list[set[str]] = field(default_factory=list)
    wish_counts: tuple[int, ...] = ()
    score: float = 0.0


@dataclass
class _Solution:
    state: _State
    menu_quote: BasketQuote | None
    shopping_list: ShoppingList
    validation: ValidationResult


def _static_score(
    recipe: Recipe, dislikes: set[int], desired: set[int], liked: set[int],
) -> float:
    score = 1.0
    if any(ri.ingredient_id in dislikes for ri in recipe.ingredients):
        score -= 0.25
    if any(ri.ingredient_id in desired for ri in recipe.ingredients):
        score += 0.25
    if recipe.id in liked:
        # Лайк — предпочтение, а не жёсткое ограничение: вес заметный,
        # но блюдо всё равно проходит проверки калорий и порций.
        score += 1.0
    return max(0.0, score)


_SNACK_FALLBACK_MIN = Decimal("0.25")
_SNACK_FALLBACK_STEP = Decimal("0.25")


def _snack_fallback_recipe(recipe: Recipe) -> Recipe:
    """Уменьшенные порции для перекусов без явной snack-классификации."""
    portion = recipe.portion_rules
    portion_max = portion.max if portion is not None else Decimal("3")
    return recipe.model_copy(update={
        "portion_rules": PortionRules(
            min=_SNACK_FALLBACK_MIN,
            max=max(portion_max, _SNACK_FALLBACK_MIN),
            step=_SNACK_FALLBACK_STEP,
        ),
        "scale_rules": ScaleRules(
            scalable=True,
            min=min(recipe.scale_rules.min, _SNACK_FALLBACK_MIN)
            if recipe.scale_rules is not None else _SNACK_FALLBACK_MIN,
            max=max(recipe.scale_rules.max, Decimal("3"))
            if recipe.scale_rules is not None else Decimal("3"),
        ),
    })


def _meal_share_pct(request: MenuRequest, meal: str) -> Decimal:
    """Доля суточной цели на слот: перекус — 10%, основные — остаток по split."""
    if meal == SNACK_MEAL:
        return Decimal(SNACK_KCAL_SHARE_PCT)
    main_share = Decimal(100 - SNACK_KCAL_SHARE_PCT * request.snacks_per_day)
    return Decimal(request.meal_split_pct.get(meal, 0)) * main_share / 100  # type: ignore[call-overload]


def _build_ctxs(
    recipes: list[Recipe], request: MenuRequest, meal: str
) -> list[_RecipeCtx]:
    dislikes = set(request.dislikes)
    desired = set(request.desired_ingredient_ids)
    liked_by_slot = request.liked_recipe_ids_by_slot
    # Слот учитывается только при наличии scoped-оценок; старые снимки — по списку any.
    liked = (
        set(liked_by_slot.get(cast(FeedbackSlot, meal)) or ())
        if liked_by_slot else set(request.liked_recipe_ids)
    )
    share = _meal_share_pct(request, meal)
    targets = [member.kcal_target * share / 100 for member in request.members]
    ctxs: list[_RecipeCtx] = []
    for recipe in recipes:
        per_portion = recipe.nutrition.per_portion
        if per_portion is None:
            continue
        kcal_pp = per_portion.kcal
        combos = _combos(recipe, request, meal)
        if not combos:
            continue
        ctxs.append(
            _RecipeCtx(
                recipe=recipe,
                kcal_pp=kcal_pp,
                combos=combos,
                min_kcal={
                    member.id: min(combo[index] for combo in combos) * kcal_pp
                    for index, member in enumerate(request.members)
                },
                max_kcal={
                    member.id: max(combo[index] for combo in combos) * kcal_pp
                    for index, member in enumerate(request.members)
                },
                dislike_hit=any(ri.ingredient_id in dislikes for ri in recipe.ingredients),
                static_score=_static_score(recipe, dislikes, desired, liked),
                meal_deviation=min(
                    sum(
                        (abs(servings * kcal_pp - target) / target
                         for servings, target in zip(combo, targets, strict=True) if target > 0),
                        _ZERO,
                    )
                    for combo in combos
                ),
            )
        )
    return ctxs


def _candidate_cap(request: MenuRequest, meal: Meal, base: int) -> int:
    """Перекусы требуют пул на весь интервал повторов, иначе beam теряет слоты."""
    if meal != SNACK_MEAL or request.snacks_per_day <= 0:
        return base
    needed = request.snacks_per_day * request.no_repeat_days
    return max(base, needed + base)


def _select_candidates(
    ctxs: list[_RecipeCtx], request: MenuRequest, limit: int
) -> list[_RecipeCtx]:
    """Детерминированный отбор по предпочтениям и достижимым целям приёма.

    Seed-shuffle сохраняет разнообразие среди одинаково подходящих рецептов.
    """
    rng = random.Random(request.seed)
    ordered = sorted(ctxs, key=lambda c: c.recipe.id)
    rng.shuffle(ordered)
    ordered.sort(key=lambda c: (-c.static_score, c.meal_deviation))
    return ordered[:limit]


def _combos(
    recipe: Recipe, request: MenuRequest, meal: str,
) -> list[tuple[Decimal, ...]]:
    """Совместимые порции семьи: масштаб проверяется до отсечения комбинаций."""
    per_portion = recipe.nutrition.per_portion
    base = recipe.base_servings
    rules = recipe.scale_rules
    assert per_portion is not None and base is not None
    grid = portion_grid(recipe)
    if not grid:
        return []
    share = _meal_share_pct(request, meal)
    targets = [member.kcal_target * share / 100 for member in request.members]
    minimum_total = base * rules.min if rules is not None else _ZERO
    maximum_total = base * rules.max if rules is not None else grid[-1] * len(targets)
    if rules is not None and not rules.scalable:
        minimum_total = base * (rules.min.to_integral_value(rounding=ROUND_CEILING) - 1)
        maximum_total = base * rules.max.to_integral_value(rounding=ROUND_FLOOR)
    combos: list[tuple[Decimal, ...]] = [()]
    for index in range(len(targets)):
        remaining = len(targets) - index - 1
        extended: list[tuple[Decimal, ...]] = []
        for prefix in combos:
            subtotal = sum(prefix, _ZERO)
            for servings in grid:
                total = subtotal + servings
                if total + grid[0] * remaining > maximum_total:
                    continue
                if total + grid[-1] * remaining < minimum_total:
                    continue
                if not remaining:
                    scale = total / base
                    if rules is not None and not rules.scalable:
                        scale = scale.to_integral_value(rounding=ROUND_CEILING)
                    if not scale_allowed(recipe, scale):
                        continue
                extended.append((*prefix, servings))
        extended.sort(key=lambda combo: (
            sum(
                (abs(servings * per_portion.kcal - target)
                 for servings, target in zip(combo, targets, strict=False)),
                _ZERO,
            ),
            combo,
        ))
        combos = extended[:_MAX_COMBOS]
    return combos


def _excluded_ingredients(request: MenuRequest, ingredients: dict[int, Ingredient]) -> dict[int, Ingredient]:
    excluded = set(request.excluded_ingredient_ids) | set(request.menu_excluded_ingredient_ids)
    excluded.update(wish.ingredient_id for wish in request.wishes if isinstance(wish, WishExclude))
    return {
        ingredient_id: ingredients[ingredient_id]
        for ingredient_id in excluded if ingredient_id in ingredients
    }


def _policy(request: MenuRequest) -> QuotePolicy:
    if request.budget_kopecks is None:
        raise ValueError("не задан бюджет для расчёта стоимости")
    return QuotePolicy(
        budget_kopecks=request.budget_kopecks,
        budget_overrun_pct=request.budget_overrun_pct,
        on_hand=request.on_hand,
        allergen_exclusions=request.allergen_exclusions,
        excluded_ingredient_ids=sorted(
            set(request.excluded_ingredient_ids)
            | set(request.menu_excluded_ingredient_ids)
            | {wish.ingredient_id for wish in request.wishes if isinstance(wish, WishExclude)}
        ),
        diet=request.diet,
        loyalty_card_enabled=request.loyalty_card_enabled,
    )


def _input_hash(
    request: MenuRequest, recipes: list[Recipe], prices: PriceSnapshot | None,
    ingredients: dict[int, Ingredient], tools: dict[str, Tool],
    history: dict[int, list[str]],
) -> str:
    payload = {
        "request": request.model_dump(mode="json"),
        "recipes": [
            recipe.model_dump(mode="json") for recipe in sorted(recipes, key=lambda recipe: recipe.id)
        ],
        "prices": prices.model_dump(mode="json") if prices is not None else None,
        "ingredients": {key: value.model_dump(mode="json") for key, value in sorted(ingredients.items())},
        "tools": {key: value.model_dump(mode="json") for key, value in sorted(tools.items())},
        "history": history,
        "algorithm_version": DEFAULTS["algorithm_version"],
    }
    return hashlib.sha256(json.dumps(payload, sort_keys=True, ensure_ascii=False).encode()).hexdigest()


def _recipe_snapshots(
    entries: list[MenuEntry],
    recipes_by_id: dict[int, Recipe],
    ingredients: dict[int, Ingredient],
    tools: dict[str, Tool],
) -> list[RecipeSnapshot]:
    snaps: list[RecipeSnapshot] = []
    for rid in sorted({e.recipe_id for e in entries if e.recipe_id is not None}):
        recipe = recipes_by_id[rid]
        snaps.append(
            RecipeSnapshot(
                recipe=recipe,
                ingredients={
                    ri.ingredient_id: ingredients[ri.ingredient_id]
                    for ri in recipe.ingredients
                    if ri.ingredient_id in ingredients
                },
                tools={tid: tools[tid] for tid in recipe.tool_ids or [] if tid in tools},
            )
        )
    return snaps


def _meal_exclusion_counts(
    candidates: CandidateSet, recipes: list[Recipe], meal: Meal,
) -> Counter[str]:
    """Причины исключения только по рецептам, подходящим для этого приёма (E2E-01).

    Иначе в сообщении «нет рецептов на завтрак» число относилось ко всему
    каталогу, а не к завтраку.
    """
    by_id = {recipe.id: recipe for recipe in recipes}
    return Counter(
        item.reason.split(":")[0] for item in candidates.excluded
        if item.recipe_id in by_id and meal in by_id[item.recipe_id].meals
    )


def _meal_exclusion_suffix(
    candidates: CandidateSet, recipes: list[Recipe], meal: Meal,
) -> str:
    """Честный хвост сообщения «нет рецептов на <приём>».

    Пустой каталог (или каталог без approved-рецептов) — это не «всё
    отфильтровано»: прежнее «причины исключения: нет» вводило в заблуждение.
    Если причины исключения есть — перечисляем их; если нет, прямо говорим,
    что подходящих рецептов нет, без фразы «причины исключения: нет».
    """
    if not any(recipe.status == "approved" for recipe in recipes):
        return f". {EMPTY_CATALOG_REASON}"
    counts = _meal_exclusion_counts(candidates, recipes, meal)
    if not counts:
        return "."
    details = ", ".join(
        f"{_EXCLUSION_LABELS.get(key, 'другие ограничения')} — {count}"
        for key, count in sorted(counts.items())
    )
    return f"; причины исключения: {details}"


def _missing_tools_reason(
    candidates: CandidateSet, recipes: list[Recipe], request: MenuRequest, tools: dict[str, Tool],
) -> str | None:
    excluded = {
        item.recipe_id for item in candidates.excluded if item.reason.startswith("tool_missing:")
    }
    if not excluded:
        return None
    available = set(request.available_tool_ids) | INVENTORY_TOOL_IDS
    missing = Counter(
        tool_id for recipe in recipes if recipe.id in excluded
        for tool_id in recipe.tool_ids or [] if tool_id not in available
    )
    labels = [
        tools[tool_id].name if tool_id in tools else tool_id
        for tool_id, _ in missing.most_common(6)
    ]
    return (
        f"Из-за неотмеченной техники исключено {len(excluded)} рецептов. "
        f"Среди недостающего: {', '.join(labels)}. "
        "Каждому рецепту нужен весь его набор техники; отмечайте только действительно имеющуюся."
    )


def _week_capacity(
    request: MenuRequest,
    recipes_by_meal: dict[Meal, list[Recipe]],
    history: dict[int, list[str]],
) -> tuple[list[str], dict[str, str]]:
    """Prove necessary weekly capacity bounds before running the heuristic search."""
    diagnostics: dict[str, str] = {}
    slot_counts = Counter(meal for meal, _ in request.slot_specs)
    slot_meals = list(dict.fromkeys(meal for meal, _ in request.slot_specs))
    pools: list[dict[Meal, list[Recipe]]] = []
    for day in range(request.duration_days):
        by_meal = {
            meal: [
                recipe for recipe in recipes_by_meal.get(meal, [])
                if not any(
                    str(recipe.id) in ids and abs(day - offset) < request.no_repeat_days
                    for offset, ids in history.items()
                )
            ]
            for meal in slot_meals
        }
        pools.append(by_meal)
        for meal, day_recipes in by_meal.items():
            diagnostics[f"day_{day + 1}_{meal}_candidates"] = str(len(day_recipes))
            diagnostics[f"day_{day + 1}_{meal}_recipe_ids"] = ",".join(
                str(recipe.id) for recipe in day_recipes
            )

    reasons: list[str] = []
    reported: set[str] = set()
    max_kcal = {
        recipe.id: max(portion_grid(recipe), default=_ZERO) * recipe.nutrition.per_portion.kcal
        for recipes in recipes_by_meal.values() for recipe in recipes
        if recipe.nutrition.per_portion is not None
    }
    for length in range(min(request.no_repeat_days, request.duration_days), 0, -1):
        for start_day in range(request.duration_days + 1 - length):
            end_day = start_day + length
            unions = {
                meal: {
                    recipe.id: recipe
                    for day in range(start_day, end_day) for recipe in pools[day][meal]
                }
                for meal in slot_meals
            }
            needed = {meal: length * slot_counts[meal] for meal in slot_meals}
            for meal, recipes in unions.items():
                if len(recipes) >= needed[meal] or meal in reported:
                    continue
                reported.add(meal)
                reason = (
                    f"{_MEAL_LABELS[meal].capitalize()}, дни {start_day + 1}–{end_day}: "
                    f"разных рецептов доступно {len(recipes)}, нужно {needed[meal]} "
                    f"при интервале повторов {request.no_repeat_days} дн."
                )
                reasons.append(reason)
            if any(len(recipes) < needed[meal] for meal, recipes in unions.items()):
                continue
            kcal_maximum = sum(
                (sum(sorted((max_kcal.get(recipe_id, _ZERO) for recipe_id in recipes),
                            reverse=True)[:needed[meal]], _ZERO)
                 for meal, recipes in unions.items()),
                _ZERO,
            )
            for member in request.members:
                target = member.kcal_target * length
                minimum = target * (100 - request.kcal_tolerance_pct) / 100
                if member.id not in reported and kcal_maximum < minimum:
                    reported.add(member.id)
                    reasons.append(
                        f"Дни {start_day + 1}–{end_day}, {member.label}: "
                        f"цель {member.kcal_target.normalize():f} ккал/день, окно {length} дн.; "
                        f"суммарная цель {target.normalize():f} ккал, "
                        f"минимум {minimum.normalize():f} ккал "
                        f"(−{request.kcal_tolerance_pct}%). Доступный максимум за это окно "
                        f"без повторов даже при максимальных порциях — "
                        f"{kcal_maximum.normalize():f} ккал. "
                        "Нужны другие подходящие рецепты; "
                        "калорийность и пищевые ограничения не изменены."
                    )
    if reasons:
        diagnostics["week_feasibility"] = "impossible"
        f"Полное меню на {days_word(request.duration_days)} невозможно при текущих ограничениях."
        reasons.append(
            "Добавьте подходящие рецепты или проверьте список действительно имеющейся техники "
            "в анкете и повторите расчёт. Анкета автоматически не изменяется."
        )
    return reasons, diagnostics


def _settings_value(key: str) -> float:
    """Фактическое значение ключа planner_* из config.toml (не DEFAULTS).

    R2: раньше бюджет читался из `DEFAULTS`, поэтому правка `config.toml`
    молча не действовала. `load_settings()` учитывает `MP_CONFIG` и дефолты.
    """
    try:
        return float(load_settings().get(key))
    except (ValueError, TypeError, KeyError):  # битый config: честный дефолт
        return float(DEFAULTS[key])


def effective_deadline_s(slot_count: int) -> float:
    """Итоговый бюджет времени подбора по числу слотов (07 §3, E2E-02).

    Один источник истины — `planner_deadline_s` (базовый минимум). Бюджет
    растёт линейно с числом слотов (`planner_deadline_per_slot_s`) и сверху
    ограничен `planner_deadline_max_s`. Все три ключа читаются из фактических
    настроек (`config.toml`/`MP_CONFIG`), а не из `DEFAULTS`.
    21 слот → 31,5 с, 93 слота → 139,5 с (при дефолтах).
    """
    base = _settings_value("planner_deadline_s")
    per_slot = _settings_value("planner_deadline_per_slot_s")
    limit = _settings_value("planner_deadline_max_s")
    return min(max(base, per_slot * max(0, slot_count)), limit)


def _record_budget(
    diagnostics: dict[str, str], *, deadline_s: float, elapsed_s: float,
    slot_count: int, stop_reason: str,
) -> None:
    """Зафиксировать бюджет и фактическое время расчёта (E2E-02).

    Попадает в `PlanResult.diagnostics`, а не в контракт `Provenance`:
    словарь расширяемый и не меняет снапшоты/схему. `stop_reason`:
    completed | timed_out | exhausted | infeasible.
    """
    diagnostics["deadline_s"] = f"{deadline_s:.3f}"
    diagnostics["elapsed_s"] = f"{elapsed_s:.3f}"
    diagnostics["slot_count"] = str(slot_count)
    diagnostics["stop_reason"] = stop_reason


def generate(
    request: MenuRequest,
    recipes: list[Recipe],
    ingredients: dict[int, Ingredient],
    prices: PriceSnapshot | None = None,
    history_recipe_ids: dict[int, list[str]] | None = None,
    deadline_s: float | None = None,
    budget_phase_s: float | None = None,
    beam_width: int | None = None,
    max_candidates_per_meal: int | None = None,
    tools: dict[str, Tool] | None = None,
) -> PlanResult:
    """Подбор 21/93 приёмов с порциями и проверками. Детерминирован при
    фиксированных входах и seed; deadline ограничивает общее время.

    `deadline_s=None` — бюджет по числу слотов из фактических настроек
    (`effective_deadline_s`). Явный `deadline_s ≤ 0` значит «бюджет уже
    исчерпан» и даёт немедленный `timed_out`. `beam_width`/`max_candidates_per_meal`
    и `budget_phase_s` при `None` берутся из config.toml (R2), иначе — явные.
    """
    start = time.monotonic()
    if deadline_s is None:
        deadline_s = effective_deadline_s(request.slot_count)
    # Отрицательный/нулевой бюджет — это «время уже вышло», а не повод
    # молча дать полный дефолт: тогда таймаут превращается в скрытый retry.
    deadline = start + max(0.0, deadline_s)
    if budget_phase_s is None:
        budget_phase_s = _settings_value("planner_budget_phase_s")
    if beam_width is None:
        beam_width = max(1, int(_settings_value("beam_width")))
    if max_candidates_per_meal is None:
        max_candidates_per_meal = max(1, int(_settings_value("max_candidates_per_meal")))
    tools = tools or {}
    history = history_recipe_ids or {}

    problems = request.validate_for_generation()
    if prices is not None:
        problems.extend(request.validate_for_pricing())
    if len(request.meals) != 3 or set(request.meals) != {"zavtrak", "obed", "uzhin"}:
        problems.append("нужны все три приёма")
    if problems:
        return PlanResult(status="invalid_request", reasons=problems)

    excluded_wishes = {wish.ingredient_id for wish in request.wishes if isinstance(wish, WishExclude)}
    recipes = [
        recipe for recipe in recipes
        if not any(item.ingredient_id in excluded_wishes for item in recipe.ingredients)
    ]
    if request.snacks_per_day > 0 and not any(SNACK_MEAL in recipe.meals for recipe in recipes):
        # Нет явных snack-рецептов: те же блюда готовим меньшими порциями.
        recipes = [_snack_fallback_recipe(recipe) for recipe in recipes]
    candidates = filter_recipes(recipes, request, ingredients=ingredients)
    diagnostics: dict[str, str] = {
        "candidates_total": str(candidates.total()),
    }
    exclusion_counts = Counter(e.reason.split(":")[0] for e in candidates.excluded)
    for reason, count in sorted(exclusion_counts.items()):
        diagnostics[f"excluded_{reason}"] = str(count)

    meals = list(request.meals)
    slot_meals = list(dict.fromkeys(meal for meal, _ in request.slot_specs))
    ctxs_by_meal: dict[str, list[_RecipeCtx]] = {}
    all_recipes_by_meal: dict[Meal, list[Recipe]] = {}
    for meal in slot_meals:
        meal_recipes = candidates.by_meal.get(meal, [])
        if not meal_recipes:
            reasons = [
                f"Нет подходящих рецептов на {_MEAL_LABELS[meal]}"
                + _meal_exclusion_suffix(candidates, recipes, meal)
            ]
            return PlanResult(status="no_solution_found", reasons=reasons, diagnostics=diagnostics)
        contexts = _build_ctxs(meal_recipes, request, meal)
        all_recipes_by_meal[meal] = [ctx.recipe for ctx in contexts]
        required_ids = {
            wish.recipe_id for wish in request.wishes
            if isinstance(wish, WishMustServe) and wish.meal == meal
        }
        candidate_cap = _candidate_cap(request, meal, max_candidates_per_meal)
        selected = _select_candidates(contexts, request, candidate_cap)
        required = [ctx for ctx in contexts if ctx.recipe.id in required_ids]
        ctxs_by_meal[meal] = required + [
            ctx for ctx in selected if ctx.recipe.id not in required_ids
        ][:max(0, candidate_cap - len(required))]

    capacity_reasons, capacity_diagnostics = _week_capacity(request, all_recipes_by_meal, history)
    diagnostics.update(capacity_diagnostics)
    if capacity_reasons:
        tool_reason = _missing_tools_reason(candidates, recipes, request, tools)
        if tool_reason is not None:
            capacity_reasons.append(tool_reason)
        draft = _partial_draft(
            _State(), request, prices, {recipe.id: recipe for recipe in recipes},
            ingredients, tools, start, diagnostics, history,
            stop_reason="infeasible", deadline_s=deadline_s,
        )
        draft.issues = capacity_reasons
        return PlanResult(
            status="no_solution_found", draft=draft, reasons=capacity_reasons,
            diagnostics=diagnostics,
        )

    # must_serve: закреплённые слоты
    pins: dict[tuple[int, str], int] = {}
    for wish in request.wishes:
        if isinstance(wish, WishMustServe):
            pins[(wish.day, wish.meal)] = wish.recipe_id
            available_ids = {c.recipe.id for c in ctxs_by_meal.get(wish.meal, [])}
            if wish.recipe_id not in available_ids:
                return PlanResult(
                    status="no_solution_found",
                    reasons=[f"обязательный рецепт id={wish.recipe_id} недоступен для {wish.meal}"],
                    diagnostics=diagnostics,
                )

    recipes_by_id = {r.id: r for r in recipes}
    ingredient_wishes = [wish for wish in request.wishes if isinstance(wish, WishIngredientMin)]
    wish_matches = {
        (meal, recipe.id): tuple(
            index for index, wish in enumerate(ingredient_wishes)
            if wish.meal == meal and any(
                item.ingredient_id in ingredients
                and wish.ingredient_group in (
                    ingredients[item.ingredient_id].department,
                    ingredients[item.ingredient_id].name,
                    *ingredients[item.ingredient_id].aliases,
                )
                for item in recipe.ingredients
            )
        )
        for recipe in recipes for meal in slot_meals
    }
    member_ids = [m.id for m in request.members]
    targets = {m.id: m.kcal_target for m in request.members}
    tol = request.kcal_tolerance_pct
    window = request.no_repeat_days
    slots = [
        (day, meal, meal_index)
        for day in range(request.duration_days)
        for meal, meal_index in request.slot_specs
    ]
    n_slots = len(slots)
    slots_per_day = request.slots_per_day

    rejected: Counter[str] = Counter()

    def available(ctx: _RecipeCtx, state: _State, day: int, meal: str) -> bool:
        recipe = ctx.recipe
        pin = pins.get((day, meal))
        if pin is not None and recipe.id != pin:
            return False
        if any(day - used_day < window for used_day in state.used_days.get(recipe.id, ())):
            rejected["repeat"] += 1
            return False
        if any(str(recipe.id) in ids and abs(day - offset) < window for offset, ids in history.items()):
            rejected["repeat"] += 1
            return False
        if any(
            pinned_id == recipe.id and (pinned_day, pinned_meal) != (day, meal)
            and 0 <= pinned_day - day < window
            for (pinned_day, pinned_meal), pinned_id in pins.items()
        ):
            rejected["repeat"] += 1
            return False
        return True

    def remaining_bounds(
        state: _State, day: int, from_meal_pos: int, chosen_id: int,
    ) -> tuple[dict[str, Decimal], dict[str, Decimal]] | None:
        """Не оставлять в beam порции, после которых день уже нельзя закончить."""
        min_sum = {mid: _ZERO for mid in member_ids}
        max_sum = {mid: _ZERO for mid in member_ids}
        for remaining_meal, _remaining_index in request.slot_specs[from_meal_pos:]:
            contexts = [
                ctx for ctx in ctxs_by_meal[remaining_meal]
                if ctx.recipe.id != chosen_id and available(ctx, state, day, remaining_meal)
            ]
            if not contexts:
                return None
            for mid in member_ids:
                min_sum[mid] += min(ctx.min_kcal[mid] for ctx in contexts)
                max_sum[mid] += max(ctx.max_kcal[mid] for ctx in contexts)
        return min_sum, max_sum

    _future_cache: dict[tuple[int, int, tuple[tuple[int, int], ...]], bool] = {}

    def future_days_possible(
        state: _State, day: int, chosen_id: int, recent: tuple[tuple[int, int], ...],
    ) -> bool:
        """Do not spend scarce recipes when later days would miss even optimistic bounds."""
        key = (day, chosen_id, recent)
        if key in _future_cache:
            return _future_cache[key]
        for future_day in range(day + 1, min(request.duration_days, day + window)):
            maximum = {mid: _ZERO for mid in member_ids}
            minimum = {mid: _ZERO for mid in member_ids}
            for future_meal, _future_index in request.slot_specs:
                contexts = [
                    ctx for ctx in ctxs_by_meal[future_meal]
                    if not (ctx.recipe.id == chosen_id and future_day - day < window)
                    and available(ctx, state, future_day, future_meal)
                ]
                if not contexts:
                    _future_cache[key] = False
                    return False
                for mid in member_ids:
                    maximum[mid] += max(ctx.max_kcal[mid] for ctx in contexts)
                    minimum[mid] += min(ctx.min_kcal[mid] for ctx in contexts)
            if any(
                maximum[mid] < targets[mid] * (100 - tol) / 100
                or minimum[mid] > targets[mid] * (100 + tol) / 100
                for mid in member_ids
            ):
                _future_cache[key] = False
                return False
        _future_cache[key] = True
        return True

    _entry_cache: dict[tuple[int, str, int, int, tuple[Decimal, ...]], MenuEntry | None] = {}


    def entry_of(
        day: int, meal: Meal, meal_index: int, ctx: _RecipeCtx, combo: tuple[Decimal, ...]
    ) -> MenuEntry | None:
        key = (day, meal, meal_index, ctx.recipe.id, combo)
        if key not in _entry_cache:
            member_servings = dict(zip(member_ids, combo, strict=True))
            try:
                _entry_cache[key] = build_entry(
                    ctx.recipe, day, meal, member_servings, meal_index,
                )
            except ValueError:
                _entry_cache[key] = None
        return _entry_cache[key]

    def wishes_possible(
        state: _State, slot_idx: int, chosen_id: int, counts: tuple[int, ...],
    ) -> bool:
        day, _, _ = slots[slot_idx]
        for index, wish in enumerate(ingredient_wishes):
            needed = wish.times - counts[index]
            if needed <= 0:
                continue
            capacity = 0
            for ctx in ctxs_by_meal[wish.meal]:
                if index not in wish_matches[(wish.meal, ctx.recipe.id)]:
                    continue
                last_day = day if ctx.recipe.id == chosen_id else -window
                for future_day, future_meal, _future_index in slots[slot_idx + 1:]:
                    if (
                        future_meal == wish.meal and future_day - last_day >= window
                        and available(ctx, state, future_day, future_meal)
                    ):
                        capacity += 1
                        last_day = future_day
                if capacity >= needed:
                    break
            if capacity < needed:
                return False
        return True

    def expand(state: _State, slot_idx: int, phase_deadline: float) -> list[_State]:
        day, meal, meal_index = slots[slot_idx]
        meal_pos = slot_idx - day * slots_per_day
        share = _meal_share_pct(request, meal)
        targets_meal = {m.id: m.kcal_target * share / 100 for m in request.members}
        out: list[_State] = []
        recent = tuple(sorted(
            (recipe_id, used_days[-1]) for recipe_id, used_days in state.used_days.items()
            if day - used_days[-1] < window
        ))
        for ctx in ctxs_by_meal[meal]:
            recipe = ctx.recipe
            if time.monotonic() > phase_deadline:
                return out
            if not available(ctx, state, day, meal):
                continue
            if not future_days_possible(state, day, recipe.id, recent):
                rejected["future"] += 1
                continue
            used = state.used_days.get(recipe.id, [])
            bounds = remaining_bounds(state, day, meal_pos + 1, recipe.id)
            if bounds is None:
                continue
            rem_min, rem_max = bounds
            matching_wishes = wish_matches[(meal, recipe.id)]
            wish_counts = tuple(
                count + (index in matching_wishes) for index, count in enumerate(state.wish_counts)
            )
            if not wishes_possible(state, slot_idx, recipe.id, wish_counts):
                continue
            wish_progress = sum(
                state.wish_counts[index] < ingredient_wishes[index].times for index in matching_wishes
            ) / max(len(ingredient_wishes), 1)
            for combo in ctx.combos:
                if time.monotonic() > phase_deadline:
                    return out
                day_kcal = {mid: state.day_kcal[day].get(mid, _ZERO) + s * ctx.kcal_pp
                            for mid, s in zip(member_ids, combo, strict=True)}
                feasible = True
                for mid in member_ids:
                    target = targets[mid]
                    hi = target * (100 + tol) / 100
                    lo = target * (100 - tol) / 100
                    kcal = day_kcal[mid]
                    if kcal > hi or kcal + rem_max[mid] < lo or kcal + rem_min[mid] > hi:
                        feasible = False
                        break
                if not feasible:
                    rejected["kcal"] += 1
                    continue
                entry = entry_of(day, meal, meal_index, ctx, combo)
                if entry is None:
                    rejected["portion"] += 1
                    continue
                slot_score = _slot_score(ctx, combo, targets_meal, state, day)
                if ingredient_wishes:
                    slot_score = slot_score * 0.8 + wish_progress * 0.2
                new = _State(
                    entries=[*state.entries, entry],
                    used_days={**state.used_days, recipe.id: [*used, day]},
                    day_kcal=[*state.day_kcal],
                    day_tags=[*state.day_tags],
                    wish_counts=wish_counts,
                    score=state.score + slot_score,
                )
                new.day_kcal[day] = day_kcal
                new.day_tags[day] = state.day_tags[day] | set(recipe.metadata.tags)
                out.append(new)
        return out

    quote_policy = _policy(request) if prices is not None else None
    quote_cache: dict[tuple[tuple[int, Decimal, Unit], ...], BasketQuote] = {}

    def quote_for(entries: list[MenuEntry]) -> BasketQuote:
        assert prices is not None and quote_policy is not None
        needs = ingredient_needs(entries)
        key = tuple((need.ingredient_id, need.quantity, need.unit) for need in needs)
        if key not in quote_cache:
            quote_cache[key] = quote(needs, prices, quote_policy, ingredients)
        return quote_cache[key]

    def cost_score(entries: list[MenuEntry], slots_done: int) -> float:
        """Оценка расхода через quote частичного меню (не чаще раза в день)."""
        if not entries:
            return 1.0
        partial = quote_for(entries)
        if partial.total_kopecks is None:
            return 0.5
        assert request.budget_kopecks is not None
        expected = request.budget_kopecks * slots_done / max(n_slots, 1)
        if partial.total_kopecks <= expected:
            return 1.0
        over = partial.total_kopecks - expected
        return max(0.0, 1.0 - over / max(expected, 1.0))

    def _slot_score(
        ctx: _RecipeCtx,
        combo: tuple[Decimal, ...],
        targets_meal: dict[str, Decimal],
        state: _State,
        day: int,
    ) -> float:
        dev = _ZERO
        for m in request.members:
            target = targets_meal[m.id]
            if target > 0:
                dev += abs(member_serving(combo, m.id) * ctx.kcal_pp - target) / target
        dev_avg = float(dev) / max(len(request.members), 1)
        score_kcal = 1.0 - min(1.0, dev_avg / float(_MEAL_BAND))
        overlap = ctx.recipe.metadata.tags and (set(ctx.recipe.metadata.tags) & state.day_tags[day])
        variety = 0.5 if overlap else 1.0
        dislike = 0.0 if ctx.dislike_hit else 1.0
        # Свежесть внутри периода: спецификация 07 §3 требует разнообразие.
        # Без неё 31 день с no_repeat_days=2 вырождается в чередование двух блюд.
        freshness = 1.0 / (1.0 + len(state.used_days.get(ctx.recipe.id, ())))
        return (0.4 * score_kcal + 0.2 * variety + 0.15 * ctx.static_score
                + 0.15 * dislike + 0.1 * freshness)

    def member_serving(combo: tuple[Decimal, ...], member_id: str) -> Decimal:
        return combo[member_ids.index(member_id)]

    def evaluate(state: _State, limit_kopecks: int | None) -> _Solution | None:
        """Потребность, необязательный quote и финальная валидация."""
        full = quote_for(state.entries) if prices is not None else None
        if (
            full is not None and full.total_kopecks is not None
            and limit_kopecks is not None and full.total_kopecks > limit_kopecks
        ):
            rejected["budget"] += 1
            return None
        shopping_list = build_shopping_list(ingredient_needs(state.entries), ingredients, request.on_hand)
        snaps = _recipe_snapshots(state.entries, recipes_by_id, ingredients, tools)
        draft = MenuDraft(
            request_snapshot=request,
            entries=state.entries,
            recipe_snapshots=snaps,
            excluded_ingredients=_excluded_ingredients(request, ingredients),
            shopping_list=shopping_list,
            price_snapshot=prices,
            quote=full,
        )
        validation = validate_menu(draft, request, history)
        blocking = [i for i in validation.issues if i.code not in _PENDING_CODES]
        if blocking:
            return None
        return _Solution(state=state, menu_quote=full, shopping_list=shopping_list, validation=validation)

    def diverse_states(states: list[_State], day: int, limit: int) -> list[_State]:
        """Разные порции одного repeat-state не должны занимать весь beam."""
        selected: list[_State] = []
        deferred: list[_State] = []
        seen: set[tuple[tuple[tuple[int, int], ...], tuple[int, ...]]] = set()
        for state in states:
            key = (
                tuple(sorted(
                    (recipe_id, days[-1]) for recipe_id, days in state.used_days.items()
                    if day - days[-1] < window
                )),
                state.wish_counts,
            )
            if key in seen:
                deferred.append(state)
                continue
            seen.add(key)
            selected.append(state)
            if len(selected) == limit:
                return selected
        selected.extend(deferred[:limit - len(selected)])
        return selected

    def search(limit_kopecks: int | None, phase_deadline: float) -> tuple[_Solution | None, _State, bool]:
        """Beam search. Возвращает (решение, лучшее состояние, timed_out)."""
        beam = [_State(
            day_kcal=[{} for _ in range(request.duration_days)],
            day_tags=[set() for _ in range(request.duration_days)],
            wish_counts=(0,) * len(ingredient_wishes),
        )]
        best = beam[0]
        for slot_idx in range(n_slots):
            if time.monotonic() > phase_deadline:
                return None, best, True
            _day, meal, _meal_index = slots[slot_idx]
            meal_pos = slot_idx - _day * slots_per_day
            next_states: list[_State] = []
            for state in beam:
                next_states.extend(expand(state, slot_idx, phase_deadline))
                if len(state.entries) > len(best.entries):
                    best = state
            if not next_states:
                diagnostics["stalled_day"] = str(_day + 1)
                diagnostics["stalled_meal"] = _MEAL_LABELS[meal]
                return None, best, time.monotonic() > phase_deadline
            # стоимость — не чаще раза в день: на последнем приёме дня
            next_states.sort(key=lambda state: -state.score)
            next_states = diverse_states(next_states, _day, beam_width * 2)
            if prices is not None and meal_pos == slots_per_day - 1:
                slots_done = slot_idx + 1
                for st in next_states:
                    if time.monotonic() > phase_deadline:
                        return None, best, True
                    st.score += cost_score(st.entries, slots_done) * 0.15 * len(meals)
            next_states.sort(key=lambda s: -s.score)
            beam = diverse_states(next_states, _day, beam_width)
            best = max(beam, key=lambda s: (len(s.entries), s.score))
        for state in beam:
            if time.monotonic() > phase_deadline:
                return None, best, True
            solution = evaluate(state, limit_kopecks)
            if solution is not None:
                return solution, state, False
        return None, best, False

    budget = request.budget_kopecks if prices is not None else None
    allowance_limit = budget * (100 + request.budget_overrun_pct) // 100 if budget is not None else None
    budget_deadline = min(start + max(0.0, budget_phase_s), deadline) if prices is not None else deadline

    solution, best_state, timed_out = search(budget, budget_deadline)
    budget_outcome: BudgetSearchOutcome = "not_attempted"
    if prices is not None:
        budget_outcome = (
            "needs_data" if solution is not None and solution.menu_quote is not None
            and solution.menu_quote.total_kopecks is None else
            "found" if solution is not None else "timed_out" if timed_out else "not_found"
        )
    diagnostics["budget_search_attempted"] = str(prices is not None).lower()
    diagnostics["budget_search_outcome"] = budget_outcome
    reserve_reason = None
    if (
        solution is None and allowance_limit is not None and budget is not None
        and allowance_limit > budget and time.monotonic() < deadline
    ):
        solution, reserve_best, timed_out = search(allowance_limit, deadline)
        if len(reserve_best.entries) >= len(best_state.entries):
            best_state = reserve_best
        if (
            solution is not None and solution.menu_quote is not None
            and solution.menu_quote.budget_status == "within_allowance"
        ):
            reserve_reason = (
                "Поиск меню до исходного бюджета завершился по времени; использован разрешённый резерв."
                if budget_outcome == "timed_out" else
                "Ограниченный поиск не нашёл меню до исходного бюджета; использован разрешённый резерв. "
                "Это не доказательство невозможности уложиться в исходный бюджет."
            )
            diagnostics["reserve_reason"] = reserve_reason

    duration_ms = int((time.monotonic() - start) * 1000)

    if solution is None:
        draft = _partial_draft(best_state, request, prices, recipes_by_id, ingredients, tools,
                               start, diagnostics, history,
                               stop_reason="timed_out" if timed_out else "exhausted",
                               deadline_s=deadline_s)
        if timed_out:
            reasons = [
                f"Расчёт прерван по времени: собрано {len(draft.entries)} из "
                f"{meals_count_genitive(request.slot_count)}. Это черновик, не готовое меню "
                f"на {days_word(request.duration_days)}.",
                TIMEOUT_REASON,
            ]
        else:
            reasons = [
                f"Меню не составлено: заполнено {len(draft.entries)} из "
                f"{meals_count_genitive(request.slot_count)}. "
                f"Это черновик, не готовое меню на {days_word(request.duration_days)}.",
                "Ограниченный поиск не нашёл полного меню. "
                "Это не доказывает, что подходящего меню не существует.",
            ]
        if "stalled_day" in diagnostics:
            reasons.append(
                f"Не удалось продолжить подбор: день {diagnostics['stalled_day']}, "
                f"{diagnostics['stalled_meal']}."
            )
        for code, message in (
            ("repeat", "Часть вариантов исключена из-за запрета повторов, включая историю меню."),
            ("kcal", "Часть сочетаний порций не позволяет выдержать суточную калорийность."),
            ("portion", "Часть порций не соответствует правилам масштабирования рецептов."),
            ("budget", "Проверенные полные варианты превышают проверяемый предел бюджета."),
        ):
            if rejected[code]:
                reasons.append(message)
                diagnostics[f"rejected_{code}"] = str(rejected[code])
        if draft.quote is not None and draft.quote.budget_status == "over_limit":
            reasons.append(
                f"Даже этот черновик стоит {Decimal(draft.quote.total_kopecks or 0) / 100:.2f} ₽; "
                f"бюджет периода — {Decimal(draft.quote.budget_kopecks) / 100:.2f} ₽ "
                f"и резерв {request.budget_overrun_pct}%."
            )
        if not timed_out:
            reasons.append(
                "Проверьте доступные рецепты и параметры расчёта, затем повторите расчёт. "
                "Аллергии и пищевые ограничения автоматически не снимаются."
            )
        if timed_out:
            reasons.append(
                f"Бюджет времени {deadline_s:.1f} с, затрачено {time.monotonic() - start:.1f} с; "
                "предел времени достигнут."
            )
        draft.issues = reasons
        return PlanResult(
            status="timed_out" if timed_out else "no_solution_found",
            draft=draft, reasons=reasons, diagnostics=diagnostics,
        )

    full_quote = solution.menu_quote
    if any(
        ingredient.ingredient_id in request.dislikes
        for entry in solution.state.entries for ingredient in entry.ingredients
    ):
        diagnostics["dislikes_relaxed"] = "меню содержит продукты из списка нежелательных"
    snaps = _recipe_snapshots(solution.state.entries, recipes_by_id, ingredients, tools)
    excluded_ingredients = _excluded_ingredients(request, ingredients)
    provenance = Provenance(
        algorithm_version=str(DEFAULTS["algorithm_version"]),
        seed=request.seed,
        input_hash=_input_hash(request, recipes, prices, ingredients, tools, history),
        duration_ms=duration_ms,
        mode="search", budget_search_attempted=prices is not None,
        budget_search_outcome=budget_outcome, reserve_reason=reserve_reason,
    )
    _record_budget(
        diagnostics, deadline_s=deadline_s, elapsed_s=duration_ms / 1000,
        slot_count=request.slot_count, stop_reason="completed",
    )

    if solution.shopping_list.unresolved or (
        full_quote is not None and (full_quote.missing or full_quote.stale)
    ):
        draft = MenuDraft(
            request_snapshot=request,
            entries=solution.state.entries,
            recipe_snapshots=snaps,
            excluded_ingredients=excluded_ingredients,
            shopping_list=solution.shopping_list,
            price_snapshot=prices,
            quote=full_quote,
            validation=solution.validation,
            provenance=provenance,
            issues=[
                *(
                    [f"нет цен: {full_quote.missing}", f"устаревшие цены: {full_quote.stale}"]
                    if full_quote is not None else []
                ),
                *(
                    [unresolved_message(ingredients, solution.shopping_list.unresolved)]
                    if solution.shopping_list.unresolved else []
                ),
            ],
        )
        return PlanResult(
            status="needs_data",
            draft=draft,
            reasons=draft.issues,
            diagnostics=diagnostics,
        )

    if solution.shopping_list.home_confirmation_pending:
        draft = MenuDraft(
            request_snapshot=request,
            entries=solution.state.entries,
            recipe_snapshots=snaps,
            excluded_ingredients=excluded_ingredients,
            shopping_list=solution.shopping_list,
            price_snapshot=prices,
            quote=full_quote,
            validation=solution.validation,
            provenance=provenance,
            issues=["домашние запасы требуют подтверждения объёма"],
        )
        return PlanResult(
            status="needs_home_confirmation",
            draft=draft,
            reasons=["подтвердите домашние количества"],
            diagnostics=diagnostics,
        )

    plan = MenuPlan(
        week_key=request.week_key,
        revision=1,
        request_snapshot=request,
        recipe_snapshots=snaps,
        excluded_ingredients=excluded_ingredients,
        shopping_list=solution.shopping_list,
        price_snapshot=prices,
        history_snapshot=[
            f"{offset}:{recipe_id}" for offset, ids in sorted(history.items()) for recipe_id in ids
        ],
        entries=solution.state.entries,
        basket_quote=full_quote,
        validation=solution.validation,
        provenance=provenance,
        created_at=datetime.now(UTC),
    )
    log.info(
        "меню готово: %s, %d приёмов, total=%s коп., %.1f с",
        request.week_key, len(plan.entries), full_quote.total_kopecks if full_quote is not None else None,
        duration_ms / 1000,
    )
    return PlanResult(status="ready", plan=plan, diagnostics=diagnostics)


def _partial_draft(
    state: _State,
    request: MenuRequest,
    prices: PriceSnapshot | None,
    recipes_by_id: dict[int, Recipe],
    ingredients: dict[int, Ingredient],
    tools: dict[str, Tool],
    start: float,
    diagnostics: dict[str, str],
    history: dict[int, list[str]],
    *,
    stop_reason: str = "exhausted",
    deadline_s: float | None = None,
) -> MenuDraft:
    entries = list(state.entries)
    partial_quote = (
        quote(ingredient_needs(entries), prices, _policy(request), ingredients)
        if entries and prices is not None else None
    )
    budget_outcome = cast(
        BudgetSearchOutcome, diagnostics.get("budget_search_outcome", "not_attempted"),
    )
    if stop_reason == "timed_out":
        budget_outcome = "timed_out"
    duration_ms = int((time.monotonic() - start) * 1000)
    draft = MenuDraft(
        request_snapshot=request,
        entries=entries,
        recipe_snapshots=_recipe_snapshots(entries, recipes_by_id, ingredients, tools),
        excluded_ingredients=_excluded_ingredients(request, ingredients),
        shopping_list=build_shopping_list(ingredient_needs(entries), ingredients, request.on_hand),
        price_snapshot=prices,
        quote=partial_quote,
        issues=[f"частичное меню: {len(entries)} из {meals_count_genitive(request.slot_count)}"],
        provenance=Provenance(
            algorithm_version=str(DEFAULTS["algorithm_version"]),
            seed=request.seed,
            input_hash=_input_hash(request, list(recipes_by_id.values()), prices, ingredients, tools, {}),
            duration_ms=duration_ms,
            mode="search",
            budget_search_attempted=diagnostics.get("budget_search_attempted") == "true",
            budget_search_outcome=budget_outcome,
            reserve_reason=diagnostics.get("reserve_reason"),
        ),
    )
    _record_budget(
        diagnostics,
        deadline_s=deadline_s if deadline_s is not None else effective_deadline_s(request.slot_count),
        elapsed_s=duration_ms / 1000,
        slot_count=request.slot_count, stop_reason=stop_reason,
    )
    draft.validation = validate_menu(draft, request, history)
    return draft
