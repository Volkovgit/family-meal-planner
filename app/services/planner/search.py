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
    Difficulty,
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
from app.services.diets import parse_diet
from app.services.planner.affordability import cost_tier, estimate_cost
from app.services.planner.filtering import filter_recipes
from app.services.planner.portions import build_entry, portion_grid, scale_allowed
from app.services.planner.preferences import (
    DIFFICULTY_ORDER,
    is_light,
    is_spicy,
    recipe_difficulty,
)
from app.services.planner.repeat_checks import REPEATED_MEALS
from app.services.planner.two_days import duplicate_two_days, order_entries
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
_MEAL_LABELS = {
    "zavtrak": "завтрак",
    "obed": "обед",
    "uzhin": "ужин",
    "priem": "дополнительный приём",
    "perekus": "перекус",
}
EMPTY_CATALOG_REASON = (
    "В каталоге нет утверждённых рецептов — добавьте или утвердите их "
    "в каталоге (раздел «Рецепты»)."
)
COMPOSITION_WARNING = (
    "У части блюд состав не проверен — проверьте аллергены в карточке/настройках"
)
ECONOMY_WARNING = (
    "В режиме «эконом» не хватило недорогих рецептов для всего меню — "
    "часть блюд может быть дороже."
)
RESTRICTIONS_HINT = (
    "Часть блюд исключена из-за аллергенов, исключённых продуктов или непроверенного "
    "состава — проверьте аллергены и исключения в настройках семьи и в карточках блюд."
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
    "budget_tier": "не подходят под режим «эконом»",
    "oven_required": "нужна духовка (режим «без духовки»)",
    "spicy": "острые блюда (режим «без острого»)",
    "disliked": "нелюбимые блюда",
    "unit_missing": "не хватает коэффициентов пересчёта единиц",
}

def exclusion_label(code: str, default: str = "другая причина") -> str:
    """Русская подпись кода причины исключения для интерфейса (P1-05)."""
    return _EXCLUSION_LABELS.get(code, default)


def meal_role_label(meal: Meal) -> str:
    """Русская подпись роли приёма для сообщений и рекомендаций (P1-05)."""
    return _MEAL_LABELS.get(meal, meal)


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
    budget_mode: str = "any", ingredients: dict[int, Ingredient] | None = None,
    *, max_total_min: int | None = None, difficulty: Difficulty | None = None,
    cook_servings: int | None = None, exclude_spicy: bool = False,
    prefer_light: bool = False,
) -> float:
    """Базовый вес рецепта: лайки/пожелания/«не люблю» и режим «эконом».

    В режиме `budget_mode == "economy"` блюда уровня «эконом» получают бонус,
    а средние — небольшой минус; дорогие обычно уже отсечены фильтром.
    Без режима «эконом» оценка прежняя.

    Мягкие предпочтения расширенной анкеты (P2-02) — `max_total_min`,
    `difficulty` (допустимый максимум сложности), `cook_servings`,
    `exclude_spicy`, `prefer_light` — меняют только вес: подходящие блюда
    поднимаются в отборе кандидатов, неподходящие не исключаются из каталога,
    поэтому генерация не блокируется (спека 06: время готовки — не жёсткий фильтр).
    """
    score = 1.0
    if any(ri.ingredient_id in dislikes for ri in recipe.ingredients):
        score -= 0.25
    if any(ri.ingredient_id in desired for ri in recipe.ingredients):
        score += 0.25
    if recipe.id in liked:
        # Лайк — предпочтение, а не жёсткое ограничение: вес заметный,
        # но блюдо всё равно проходит проверки калорий и порций.
        score += 1.0
    if budget_mode == "economy":
        tier = cost_tier(recipe, ingredients)
        # Заметный бонус недорогим блюдам: поиск выбирает их, когда это
        # позволяет калорийность/повторы, но не ломает фиксированные проверки.
        score += 1.5 if tier == 0 else 0.25 if tier == 1 else -1.5
    if max_total_min is not None:
        total = recipe.metadata.total_min
        if total is None:
            score -= 0.15
        elif total <= max_total_min:
            score += 0.6
        else:
            score -= 0.6
    if difficulty is not None:
        limit = DIFFICULTY_ORDER[difficulty]
        score += 0.4 if DIFFICULTY_ORDER[recipe_difficulty(recipe)] <= limit else -0.6
    if cook_servings is not None and recipe.base_servings is not None:
        ratio = Decimal(cook_servings) / recipe.base_servings
        score += 0.2 if Decimal("0.5") <= ratio <= Decimal("2") else -0.2
    if exclude_spicy:
        score += -0.8 if is_spicy(recipe, ingredients) else 0.3
    if prefer_light:
        score += 0.4 if is_light(recipe, ingredients) else -0.4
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


def _recipe_has_unreviewed_composition(
    recipe: Recipe, ingredients: dict[int, Ingredient] | None,
) -> bool:
    """True, если состав хотя бы одного ингредиента рецепта не проверен."""
    for item in recipe.ingredients:
        ingredient = ingredients.get(item.ingredient_id) if ingredients is not None else None
        if ingredient is None or not ingredient.composition_reviewed:
            return True
    return False


def _has_unreviewed_candidates(
    candidates: CandidateSet, ingredients: dict[int, Ingredient],
) -> bool:
    seen: set[int] = set()
    for recipes in candidates.by_meal.values():
        for recipe in recipes:
            if recipe.id in seen:
                continue
            seen.add(recipe.id)
            if _recipe_has_unreviewed_composition(recipe, ingredients):
                return True
    return False


def _has_expensive_candidates(
    candidates: CandidateSet, ingredients: dict[int, Ingredient] | None,
) -> bool:
    seen: set[int] = set()
    for recipes in candidates.by_meal.values():
        for recipe in recipes:
            if recipe.id in seen:
                continue
            seen.add(recipe.id)
            if estimate_cost(recipe, ingredients).is_expensive:
                return True
    return False


def _build_ctxs(
    recipes: list[Recipe], request: MenuRequest, meal: Meal,
    ingredients: dict[int, Ingredient] | None = None,
) -> list[_RecipeCtx]:
    dislikes = set(request.dislikes)
    desired = set(request.desired_ingredient_ids)
    liked_by_slot = request.liked_recipe_ids_by_slot
    # Слот учитывается только при наличии scoped-оценок; старые снимки — по списку any.
    liked = (
        set(liked_by_slot.get(cast(FeedbackSlot, meal)) or ())
        if liked_by_slot else set(request.liked_recipe_ids)
    )
    targets = [request.slot_kcal_target(member, meal) for member in request.members]
    restrictions_active = bool(request.allergen_exclusions) or parse_diet(request.diet).active
    ctxs: list[_RecipeCtx] = []
    for recipe in recipes:
        per_portion = recipe.nutrition.per_portion
        if per_portion is None:
            continue
        kcal_pp = per_portion.kcal
        combos = _combos(recipe, request, meal)
        if not combos:
            continue
        score = _static_score(
            recipe, dislikes, desired, liked, request.budget_mode, ingredients,
            max_total_min=request.max_total_min, difficulty=request.difficulty,
            cook_servings=request.cook_servings,
            exclude_spicy=request.exclude_spicy,
            prefer_light=request.prefer_light,
        )
        # Fallback-рецепты с непроверенным составом не должны вытеснять
        # проверенные: при прочих равных поиск предпочитает безопасные.
        if restrictions_active and _recipe_has_unreviewed_composition(recipe, ingredients):
            score = max(0.0, score - 0.75)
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
                static_score=score,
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


def _soft_preference_diagnostics(
    request: MenuRequest, candidates: CandidateSet, ingredients: dict[int, Ingredient],
) -> dict[str, str]:
    """Отчёт по мягким предпочтениям (P2-02): сколько рецептов им соответствует.

    Мягкие предпочтения не исключают блюда, поэтому диагностика честно
    показывает, если каталог не смог их выполнить: «меню собрано, но
    предпочтение не учтено».
    """
    diagnostics: dict[str, str] = {}
    pool = {recipe.id: recipe for recipes in candidates.by_meal.values() for recipe in recipes}
    if request.max_total_min is not None:
        fitting = sum(
            1 for recipe in pool.values()
            if recipe.metadata.total_min is not None
            and recipe.metadata.total_min <= request.max_total_min
        )
        diagnostics["soft_time_fitting"] = str(fitting)
    if request.difficulty is not None:
        limit = DIFFICULTY_ORDER[request.difficulty]
        fitting = sum(
            1 for recipe in pool.values() if DIFFICULTY_ORDER[recipe_difficulty(recipe)] <= limit
        )
        diagnostics["soft_difficulty_fitting"] = str(fitting)
    if request.exclude_spicy:
        fitting = sum(1 for recipe in pool.values() if not is_spicy(recipe, ingredients))
        diagnostics["soft_not_spicy_fitting"] = str(fitting)
    if request.prefer_light:
        fitting = sum(1 for recipe in pool.values() if is_light(recipe, ingredients))
        diagnostics["soft_light_fitting"] = str(fitting)
    return diagnostics


def _prefer_candidates(
    ctxs: list[_RecipeCtx], request: MenuRequest, limit: int,
) -> tuple[list[_RecipeCtx], bool]:
    """Выбрать кандидатов с учётом мягких предпочтений, оставив место для остальных.

    Большинство вакансий занимают кандидаты, реально соответствующие
    предпочтению (время и/или сложность). Но предпочтение — не фильтр: часть
    пула резервируется под остальные блюда, иначе для семьи из 2+ едоков
    «удобные» рецепты могут не покрыть калорийность/окно повторов (например,
    недорогие блюда до 45 минут уступают по калорийности дорогим/долгим), и
    поиск упирается в пустой слот, хотя в каталоге есть подходящие варианты.
    Остальные включаются с меньшим весом и используются, только если без них
    меню не собрать; флаг `relaxed` говорит, что предпочтений не хватило даже
    на основную часть пула. Жёсткие ограничения (аллергены, диета, инструменты)
    уже применены фильтром.
    """
    if request.max_total_min is None and request.difficulty is None:
        return _select_candidates(ctxs, request, limit), False
    preferred = [ctx for ctx in ctxs if _matches_preferences(ctx.recipe, request)]
    others = [ctx for ctx in ctxs if not _matches_preferences(ctx.recipe, request)]
    if not preferred:
        return _select_candidates(ctxs, request, limit), True
    reserve = min(len(others), max(1, limit // 3))
    selected = _select_candidates(preferred, request, limit - reserve)
    chosen_ids = {ctx.recipe.id for ctx in selected}
    if reserve:
        rest = _select_candidates(others, request, reserve)
        selected = [*selected, *rest]
        chosen_ids.update(ctx.recipe.id for ctx in rest)
    if len(selected) < limit:
        remaining = [
            ctx for ctx in ctxs if ctx.recipe.id not in chosen_ids
        ]
        fill = _select_candidates(remaining, request, limit - len(selected))
        selected = [*selected, *fill]
    # Ослабление — только если подходящих рецептов не хватило на основную
    # часть пула (а не из-за резерва под остальные блюда); если все рецепты
    # соответствуют предпочтениям, ослаблять нечего.
    relaxed = bool(others) and len(preferred) < max(1, limit - reserve)
    return selected, relaxed


def _matches_preferences(recipe: Recipe, request: MenuRequest) -> bool:
    """Рецепт в пределах мягких предпочтений времени и сложности."""
    if request.max_total_min is not None:
        total = recipe.metadata.total_min
        if total is None or total > request.max_total_min:
            return False
    if request.difficulty is None:
        return True
    return DIFFICULTY_ORDER[recipe_difficulty(recipe)] <= DIFFICULTY_ORDER[request.difficulty]


def _soft_preferences_violated(
    request: MenuRequest, entries: list[MenuEntry], recipes_by_id: dict[int, Recipe],
    ingredients: dict[int, Ingredient],
) -> bool:
    """True, если итоговое меню не выполнило хотя бы одно мягкое предпочтение.

    Проверяются только явно заданные предпочтения: пустая анкета (все
    дефолты) всегда даёт False, поэтому прежняя генерация не меняется.
    """
    has_soft = (
        request.max_total_min is not None
        or request.difficulty is not None
        or request.exclude_spicy
        or request.prefer_light
    )
    if not has_soft:
        return False
    for entry in entries:
        if entry.recipe_id is None:
            continue
        recipe = recipes_by_id.get(entry.recipe_id)
        if recipe is None:
            continue
        if not _matches_preferences(recipe, request):
            return True
        if request.exclude_spicy and is_spicy(recipe, ingredients):
            return True
        if request.prefer_light and not is_light(recipe, ingredients):
            return True
    return False


def _combos(
    recipe: Recipe, request: MenuRequest, meal: Meal,
) -> list[tuple[Decimal, ...]]:
    """Совместимые порции семьи: масштаб проверяется до отсечения комбинаций."""
    per_portion = recipe.nutrition.per_portion
    base = recipe.base_servings
    rules = recipe.scale_rules
    assert per_portion is not None and base is not None
    snack_cap = request.snack_max_kcal if meal == "perekus" else None
    grid = portion_grid(recipe)
    if not grid:
        return []
    targets = [request.slot_kcal_target(member, meal) for member in request.members]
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
                # Лимит перекуса проверяем до обрезки до _MAX_COMBOS.
                if snack_cap is not None and servings * per_portion.kcal > snack_cap:
                    continue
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
        if item.recipe_id in by_id and by_id[item.recipe_id].supports_meal(meal)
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


def _shortage_recommendation(
    request: MenuRequest, meal: Meal, available: int, needed: int, length: int,
) -> str:
    """Конкретная подсказка, когда на приём не хватает разных рецептов (P1-05).

    Показываем, сколько рецептов нужно и сколько есть, предлагаем уменьшить
    окно повторов до 2 (если оно больше 2), добавить технику или снять
    отдельные исключения. Текст человеческий, ссылки добавляет веб-страница
    `/candidates` (здесь — только причина и направление действия).
    """
    role_counts = Counter(meal for meal, _ in request.slot_specs())
    per_day = role_counts[meal]
    shortfall = needed - available
    last_two = shortfall % 100
    last_one = shortfall % 10
    if 11 <= last_two <= 14:
        shortfall_word = "рецептов"
    elif last_one == 1:
        shortfall_word = "рецепт"
    elif 2 <= last_one <= 4:
        shortfall_word = "рецепта"
    else:
        shortfall_word = "рецептов"
    parts = [
        f"Не хватает {shortfall} {shortfall_word} на {_MEAL_LABELS[meal]} "
        f"для {length} дн. с окном повторов {request.no_repeat_days} дн.",
    ]
    # Сколько дней можно закрыть текущим набором (целыми днями).
    if per_day > 0 and available > 0:
        cover_days = available // per_day
        if cover_days > 0:
            parts.append(
                f"Текущего набора хватит не более чем на {cover_days} дн. без повторов."
            )
    suggestions: list[str] = []
    if request.no_repeat_days > 2:
        suggestions.append("уменьшите окно повторов до 2 дн. («Повторы блюд»)")
    suggestions.append("добавьте подходящие рецепты в каталог или отметьте недостающую технику")
    suggestions.append("снимите отдельные исключения продуктов в настройках семьи или анкете")
    parts.append("Что сделать: " + "; ".join(suggestions) + ".")
    return " ".join(parts)


def _week_capacity(
    request: MenuRequest,
    recipes_by_meal: dict[Meal, list[Recipe]],
    history: dict[int, list[str]],
) -> tuple[list[str], dict[str, str]]:
    """Prove necessary weekly capacity bounds before running the heuristic search."""
    diagnostics: dict[str, str] = {}
    role_counts = Counter(meal for meal, _ in request.slot_specs)
    # P2-03: при «готовить на два дня» подбираются только дни-источники
    # (`planned_days`), дни-повторы получают блюда предыдущего дня — ёмкость
    # окна повторов считается по подбираемым дням, а диаграмма по дням
    # периода остаётся той же.
    planned = request.planned_days()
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
    # Дни-источники идут через один (чётные дни); при «готовить на два дня»
    # окно повторов проверяется по ним, а не по всем дням периода.
    source_pools = [pools[day] for day in planned] if request.cook_two_days else pools
    source_days = planned if request.cook_two_days else list(range(request.duration_days))
    window_limit = min(request.no_repeat_days, len(source_days))

    reasons: list[str] = []
    reported: set[str] = set()
    max_kcal = {
        recipe.id: max(portion_grid(recipe), default=_ZERO) * recipe.nutrition.per_portion.kcal
        for recipes in recipes_by_meal.values() for recipe in recipes
        if recipe.nutrition.per_portion is not None
    }
    for length in range(window_limit, 0, -1):
        for start_day in range(len(source_pools) + 1 - length):
            end_day = start_day + length
            unions = {
                meal: {
                    recipe.id: recipe
                    for day in range(start_day, end_day) for recipe in source_pools[day][meal]
                }
                for meal in slot_meals
            }
            for meal, recipes in unions.items():
                needed = length * role_counts[meal]
                if len(recipes) >= needed or meal in reported:
                    continue
                reported.add(meal)
                reason = (
                    f"{_MEAL_LABELS[meal].capitalize()}, дни {start_day + 1}–{end_day}: "
                    f"разных рецептов доступно {len(recipes)}, нужно {needed} "
                    f"при интервале повторов {request.no_repeat_days} дн. "
                    f"{_shortage_recommendation(request, meal, len(recipes), needed, length)}"
                )
                reasons.append(reason)
            if any(
                len(recipes) < length * role_counts[meal] for meal, recipes in unions.items()
            ):
                continue
            kcal_maximum = sum(
                (
                    sum(
                        sorted(
                            (max_kcal.get(recipe_id, _ZERO) for recipe_id in recipes),
                            reverse=True,
                        )[:length * role_counts[meal]],
                        _ZERO,
                    )
                    for meal, recipes in unions.items()
                ),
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
        reasons.append(
            f"Полное меню на {days_word(request.duration_days)} невозможно при текущих ограничениях."
        )
        reasons.append(
            "Добавьте подходящие рецепты или проверьте список действительно имеющейся техники "
            "в анкете и повторите расчёт. Анкета автоматически не изменяется."
        )
    return reasons, diagnostics


@dataclass(frozen=True)
class MealShortage:
    """Нехватка рецептов на роль приёма с окном повторов (P1-05, `/candidates`)."""

    meal: Meal
    label: str
    available: int
    needed: int
    slots_per_day: int
    days_covered: int


def _meal_shortages(
    request: MenuRequest, candidates: CandidateSet,
) -> list[MealShortage]:
    """По каким ролям приёмов не хватает рецептов при окне `no_repeat_days`.

    Считается та же необходимая оценка, что в `_week_capacity`: за окно длиной
    `no_repeat_days` нужно `окно × слотов_в_день` разных рецептов. Возвращает
    строки для всех ролей, где рецептов меньше; пустой список — хватает.
    """
    role_counts = Counter(meal for meal, _ in request.slot_specs())
    window = min(request.no_repeat_days, request.duration_days)
    shortages: list[MealShortage] = []
    for meal in request.slot_roles:
        available = len(candidates.by_meal.get(meal, []))
        per_day = role_counts[meal]
        needed = window * per_day
        if available >= needed:
            continue
        days_covered = available // per_day if per_day > 0 else 0
        shortages.append(MealShortage(
            meal=meal,
            label=meal_role_label(meal),
            available=available,
            needed=needed,
            slots_per_day=per_day,
            days_covered=days_covered,
        ))
    return shortages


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
    *,
    relax_economy: bool = False,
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
    candidates = filter_recipes(
        recipes, request, ingredients=ingredients, relax_economy=relax_economy,
    )
    diagnostics: dict[str, str] = {
        "candidates_total": str(candidates.total()),
    }
    exclusion_counts = Counter(e.reason.split(":")[0] for e in candidates.excluded)
    for reason, count in sorted(exclusion_counts.items()):
        diagnostics[f"excluded_{reason}"] = str(count)
    for key, value in _soft_preference_diagnostics(request, candidates, ingredients).items():
        diagnostics[key] = value

    warnings: list[str] = []
    restrictions_active = bool(request.allergen_exclusions) or parse_diet(request.diet).active
    composition_fallback = restrictions_active and _has_unreviewed_candidates(candidates, ingredients)
    if composition_fallback:
        diagnostics["composition_fallback"] = "1"
        diagnostics["composition_unknown_warning"] = COMPOSITION_WARNING
        warnings.append(COMPOSITION_WARNING)
        log.info("подбор меню: использован fallback по непроверенному составу (%s)", request.week_key)
    economy_relaxed = (
        request.budget_mode == "economy"
        and _has_expensive_candidates(candidates, ingredients)
    )
    if economy_relaxed:
        diagnostics["economy_relaxed"] = "1"
        diagnostics["economy_warning"] = ECONOMY_WARNING
        warnings.append(ECONOMY_WARNING)
        log.info(
            "подбор меню: режим «эконом» ослаблен из-за нехватки дешёвых рецептов (%s)",
            request.week_key,
        )
    restrictions_excluded = any(
        exclusion_counts.get(code, 0) > 0
        for code in ("allergen", "excluded_ingredient", "composition_unknown")
    )

    def economy_retry_allowed(*, timed_out: bool = False) -> bool:
        """Можно ли ослабить строгий «эконом» и повторить расчёт с полным пулом."""
        return (
            request.budget_mode == "economy"
            and not relax_economy
            and not economy_relaxed
            and not timed_out
            and time.monotonic() < deadline
        )

    def retry_relaxed_economy() -> PlanResult:
        retry = generate(
            request=request, recipes=recipes, ingredients=ingredients, prices=prices,
            history_recipe_ids=history, deadline_s=max(0.0, deadline - time.monotonic()),
            budget_phase_s=budget_phase_s, beam_width=beam_width,
            max_candidates_per_meal=max_candidates_per_meal, tools=tools,
            relax_economy=True,
        )
        retry.diagnostics.setdefault("economy_relaxed", "1")
        retry.diagnostics.setdefault("economy_warning", ECONOMY_WARNING)
        if ECONOMY_WARNING not in retry.reasons and retry.status in {
            "ready", "needs_data", "needs_home_confirmation",
        }:
            retry.reasons.append(ECONOMY_WARNING)
        retry.diagnostics["deadline_s"] = f"{deadline_s:.3f}"
        retry.diagnostics["elapsed_s"] = f"{time.monotonic() - start:.3f}"
        log.info("подбор меню: строгий «эконом» не дал меню, выполнен fallback (%s)", request.week_key)
        return retry

    roles = list(request.slot_roles)
    specs = request.slot_specs()
    slots_per_day = len(specs)
    ctxs_by_meal: dict[Meal, list[_RecipeCtx]] = {}
    all_recipes_by_meal: dict[Meal, list[Recipe]] = {}
    soft_relaxed_meals: list[str] = []
    for meal in roles:
        meal_recipes = candidates.by_meal.get(meal, [])
        if not meal_recipes:
            reasons = [
                f"Нет подходящих рецептов на {_MEAL_LABELS[meal]}"
                + _meal_exclusion_suffix(candidates, recipes, meal),
                *warnings,
            ]
            if restrictions_excluded or composition_fallback:
                reasons.append(RESTRICTIONS_HINT)
            return PlanResult(
                status="no_solution_found", reasons=list(dict.fromkeys(reasons)),
                diagnostics=diagnostics,
            )
        contexts = _build_ctxs(meal_recipes, request, meal, ingredients)
        all_recipes_by_meal[meal] = [ctx.recipe for ctx in contexts]
        required_ids = {
            wish.recipe_id for wish in request.wishes
            if isinstance(wish, WishMustServe) and wish.meal == meal
        }
        candidate_cap = _candidate_cap(request, meal, max_candidates_per_meal)
        selected, relaxed = _prefer_candidates(contexts, request, candidate_cap)
        if relaxed:
            soft_relaxed_meals.append(meal)
        required = [ctx for ctx in contexts if ctx.recipe.id in required_ids]
        ctxs_by_meal[meal] = required + [
            ctx for ctx in selected if ctx.recipe.id not in required_ids
        ][:max(0, candidate_cap - len(required))]
    if soft_relaxed_meals:
        diagnostics["soft_preferences_relaxed"] = ",".join(soft_relaxed_meals)
        log.info(
            "мягкие предпочтения ослаблены для приёмов: %s",
            ", ".join(soft_relaxed_meals),
        )

    capacity_reasons, capacity_diagnostics = _week_capacity(request, all_recipes_by_meal, history)
    diagnostics.update(capacity_diagnostics)
    if capacity_reasons:
        if economy_retry_allowed():
            # Строгий пул прошёл проверку по числу рецептов, но не по
            # калорийности/окну повторов — пробуем полный пул с предупреждением.
            return retry_relaxed_economy()
        tool_reason = _missing_tools_reason(candidates, recipes, request, tools)
        if tool_reason is not None:
            capacity_reasons.append(tool_reason)
        capacity_reasons.extend(warnings)
        if restrictions_excluded or composition_fallback:
            capacity_reasons.append(RESTRICTIONS_HINT)
        capacity_reasons = list(dict.fromkeys(capacity_reasons))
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
    pins: dict[tuple[int, Meal, int], int] = {}
    for wish in request.wishes:
        if isinstance(wish, WishMustServe):
            pins[(wish.day, wish.meal, 0)] = wish.recipe_id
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
        for recipe in recipes for meal in roles
    }
    member_ids = [m.id for m in request.members]
    targets = {m.id: m.kcal_target for m in request.members}
    tol = request.kcal_tolerance_pct
    window = request.no_repeat_days
    # P2-03: при «готовить на два дня» подбираются только дни-источники
    # (`planned_days`); обед/ужин/доп. приёмы/перекусы дня N+1 потом
    # дублируются с источника (`duplicate_two_days`). Последний день
    # нечётного периода — одиночный (день без пары): обед/ужин/доп. приёмы/
    # перекусы берутся с предыдущего дня (как повтор), свой подбирается
    # только завтрак.
    source_days = request.planned_days() if request.cook_two_days else list(
        range(request.duration_days)
    )
    solo_days = set(range(request.duration_days)) - set(source_days)
    solo_meals = [spec for spec in specs if spec[0] not in REPEATED_MEALS]
    slots = [
        (day, meal, slot_index)
        for day in source_days
        for meal, slot_index in specs
    ]
    for day in sorted(solo_days):
        for meal, slot_index in solo_meals:
            slots.append((day, meal, slot_index))
    n_slots = len(slots)
    slots_per_day = request.slots_per_day

    rejected: Counter[str] = Counter()

    def available(ctx: _RecipeCtx, state: _State, day: int, meal: Meal, slot_index: int) -> bool:
        recipe = ctx.recipe
        pin = pins.get((day, meal, slot_index))
        if pin is not None and recipe.id != pin:
            return False
        if any(day - used_day < window for used_day in state.used_days.get(recipe.id, ())):
            rejected["repeat"] += 1
            return False
        if any(str(recipe.id) in ids and abs(day - offset) < window for offset, ids in history.items()):
            rejected["repeat"] += 1
            return False
        if any(
            pinned_id == recipe.id and (pinned_day, pinned_meal, pinned_slot) != (day, meal, slot_index)
            and 0 <= pinned_day - day < window
            for (pinned_day, pinned_meal, pinned_slot), pinned_id in pins.items()
        ):
            rejected["repeat"] += 1
            return False
        return True

    def remaining_bounds(
        state: _State, day: int, from_slot_pos: int, chosen_id: int,
    ) -> tuple[dict[str, Decimal], dict[str, Decimal]] | None:
        """Не оставлять в beam порции, после которых день уже нельзя закончить."""
        min_sum = {mid: _ZERO for mid in member_ids}
        max_sum = {mid: _ZERO for mid in member_ids}
        for remaining_meal, remaining_slot in specs[from_slot_pos:]:
            contexts = [
                ctx for ctx in ctxs_by_meal[remaining_meal]
                if ctx.recipe.id != chosen_id and available(ctx, state, day, remaining_meal, remaining_slot)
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
        source_days = request.planned_days() if request.cook_two_days else list(
            range(request.duration_days)
        )
        # Дни-источники при «готовить на два дня» идут через один: разрыв в
        # `window` дней-источников — это `2 × window` по номеру дня.
        limit_gap = window * 2 if request.cook_two_days else window
        for future_day in source_days:
            if not day < future_day < day + limit_gap:
                continue
            maximum = {mid: _ZERO for mid in member_ids}
            minimum = {mid: _ZERO for mid in member_ids}
            for future_meal, future_slot in specs:
                if future_day in solo_days and future_meal in REPEATED_MEALS:
                    continue
                contexts = [
                    ctx for ctx in ctxs_by_meal[future_meal]
                    if not (ctx.recipe.id == chosen_id and future_day - day < window)
                    and available(ctx, state, future_day, future_meal, future_slot)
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

    _entry_cache: dict[tuple[int, Meal, int, int, tuple[Decimal, ...]], MenuEntry | None] = {}

    def entry_of(
        day: int, meal: Meal, slot_index: int, ctx: _RecipeCtx, combo: tuple[Decimal, ...]
    ) -> MenuEntry | None:
        key = (day, meal, slot_index, ctx.recipe.id, combo)
        if key not in _entry_cache:
            member_servings = dict(zip(member_ids, combo, strict=True))
            try:
                _entry_cache[key] = build_entry(
                    ctx.recipe, day, meal, member_servings, slot_index=slot_index,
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
                for future_day, future_meal, future_slot in slots[slot_idx + 1:]:
                    if (
                        future_meal == wish.meal and future_day - last_day >= window
                        and available(ctx, state, future_day, future_meal, future_slot)
                    ):
                        capacity += 1
                        last_day = future_day
                if capacity >= needed:
                    break
            if capacity < needed:
                return False
        return True

    def expand(state: _State, slot_idx: int, phase_deadline: float) -> list[_State]:
        day, meal, slot_index = slots[slot_idx]
        # Позиция слота в дневной последовательности `specs`: у одиночного
        # дня (нечётный хвост «готовить на два дня») обязателен только
        # завтрак, его позиция — первая; остальные слоты дня закрыты
        # дублированием предыдущего дня.
        spec_pos = 0 if day in solo_days else specs.index((meal, slot_index))
        targets_meal = {m.id: request.slot_kcal_target(m, meal) for m in request.members}
        out: list[_State] = []
        recent = tuple(sorted(
            (recipe_id, used_days[-1]) for recipe_id, used_days in state.used_days.items()
            if day - used_days[-1] < window
        ))
        for ctx in ctxs_by_meal[meal]:
            recipe = ctx.recipe
            if time.monotonic() > phase_deadline:
                return out
            if not available(ctx, state, day, meal, slot_index):
                continue
            if not future_days_possible(state, day, recipe.id, recent):
                rejected["future"] += 1
                continue
            used = state.used_days.get(recipe.id, [])
            bounds = remaining_bounds(state, day, spec_pos + 1, recipe.id)
            if bounds is None:
                rejected["future"] += 1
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
                entry = entry_of(day, meal, slot_index, ctx, combo)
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
        if request.cook_two_days:
            # P2-03: на днях-источниках раскладываем повторы на дни N+1.
            final_entries = duplicate_two_days(
                state.entries, request, recipes_by_id, final=True,
            ).entries
        else:
            final_entries = order_entries(state.entries, request)
        full = quote_for(final_entries) if prices is not None else None
        if (
            full is not None and full.total_kopecks is not None
            and limit_kopecks is not None and full.total_kopecks > limit_kopecks
        ):
            rejected["budget"] += 1
            return None
        shopping_list = build_shopping_list(
            ingredient_needs(final_entries), ingredients, request.on_hand,
        )
        snaps = _recipe_snapshots(final_entries, recipes_by_id, ingredients, tools)
        draft = MenuDraft(
            request_snapshot=request,
            entries=final_entries,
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

    def final_entries_of(state: _State) -> list[MenuEntry]:
        """Записи меню для итогового документа: повторы «готовить на два дня»
        и порядок «день → роли дня». `state.entries` остаётся днями-источниками
        в порядке подбора (он нужен поиску и `evaluate`)."""
        if request.cook_two_days:
            return duplicate_two_days(
                state.entries, request, recipes_by_id, final=True,
            ).entries
        return order_entries(state.entries, request)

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
            _day, meal, _slot_index = slots[slot_idx]
            next_states: list[_State] = []
            for state in beam:
                next_states.extend(expand(state, slot_idx, phase_deadline))
                if len(state.entries) > len(best.entries):
                    best = state
            if not next_states:
                diagnostics["stalled_day"] = str(_day + 1)
                diagnostics["stalled_meal"] = request.slot_label(meal, _slot_index).lower()
                return None, best, time.monotonic() > phase_deadline
            # стоимость — не чаще раза в день: на последнем приёме дня
            next_states.sort(key=lambda state: -state.score)
            next_states = diverse_states(next_states, _day, beam_width * 2)
            if prices is not None and slot_idx % slots_per_day == slots_per_day - 1:
                slots_done = slot_idx + 1
                for st in next_states:
                    if time.monotonic() > phase_deadline:
                        return None, best, True
                    st.score += cost_score(st.entries, slots_done) * 0.15 * slots_per_day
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

    if solution is None and economy_retry_allowed(timed_out=timed_out):
        # Строгий «эконом» не смог заполнить меню (например, дешёвых рецептов
        # хватило по количеству, но не по калорийности/порциям) — ослабляем
        # фильтр и пробуем ещё раз с полным пулом в оставшееся время.
        return retry_relaxed_economy()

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
        reasons.extend(warnings)
        if restrictions_excluded or composition_fallback:
            reasons.append(RESTRICTIONS_HINT)
        reasons = list(dict.fromkeys(reasons))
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
    # P2-03: итоговые записи — повторы дней-повторов (если флаг) и порядок
    # «день → роли дня»; `state.entries` хранит только дни-источники.
    layout = (
        duplicate_two_days(solution.state.entries, request, recipes_by_id, final=True)
        if request.cook_two_days else None
    )
    final_entries = layout.entries if layout is not None else order_entries(
        solution.state.entries, request,
    )
    if layout is not None:
        diagnostics["cook_two_days"] = "1"
        diagnostics["cook_two_days_duplicated"] = str(layout.duplicated)
        if layout.skipped:
            diagnostics["cook_two_days_skipped"] = ",".join(layout.skipped)
    # Честная пометка, если мягкие предпочтения (время/сложность/острота/ПП)
    # каталог выполнить не смог: меню собрано, но предпочтение учтено не везде.
    if _soft_preferences_violated(request, final_entries, recipes_by_id, ingredients):
        diagnostics["soft_preferences_relaxed"] = "меню содержит блюда вне мягких предпочтений"
        log.info("мягкие предпочтения учтены не во всех слотах меню %s", request.week_key)
    snaps = _recipe_snapshots(final_entries, recipes_by_id, ingredients, tools)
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
            entries=final_entries,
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
                *warnings,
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
            entries=final_entries,
            recipe_snapshots=snaps,
            excluded_ingredients=excluded_ingredients,
            shopping_list=solution.shopping_list,
            price_snapshot=prices,
            quote=full_quote,
            validation=solution.validation,
            provenance=provenance,
            issues=["домашние запасы требуют подтверждения объёма", *warnings],
        )
        return PlanResult(
            status="needs_home_confirmation",
            draft=draft,
            reasons=["подтвердите домашние количества", *warnings],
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
        entries=final_entries,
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
    return PlanResult(status="ready", plan=plan, reasons=warnings, diagnostics=diagnostics)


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
    if request.cook_two_days and entries:
        # P2-03: черновик показывает и повторы дней-источников на N+1.
        entries = duplicate_two_days(entries, request, recipes_by_id, final=True).entries
    else:
        entries = order_entries(entries, request) if entries else entries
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
