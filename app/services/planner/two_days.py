"""«Готовить на два дня» (P2-03): день N+1 повторяет обед/ужин/доп. приёмы дня N.

Модуль — чистые функции над `MenuEntry`/`MenuRequest`, без БД и сети:

- `duplicate_two_days(entries, request, recipes, final=...)` — копии записей
  дня-источника (чётный день) на следующий день (`day + 1`): обед, ужин,
  дополнительные приёмы и перекусы повторяются, завтрак не дублируется
  (каждый день свой). Порции повтора пересчитываются по канону дня
  (`build_entry_with_scale`), ингредиенты — по масштабу рецепта; `cook_servings`
  остаётся мягким предпочтением P2-02 и не меняет норму порций одного дня.
  Перед построением проверяется, что масштаб рецепта допустим по
  `scale_rules`: если нет — слот не дублируется (черновик остаётся неполным,
  а не ломает контракт `MenuEntry`).
- `two_days_total(...)` — суммарные порции слота-источника для повтора:
  каждый день получает порции дня-источника; при масштабе вне правил — None.
- Сверка дня-повтора с источником — `repeat_checks.repeat_mismatch_reasons`.

Дни-повторы в проверке окна повторов (`repeat_window`) не участвуют — см.
`app.services.planner.validate.validate_menu`.
"""
from __future__ import annotations

from collections.abc import Iterable
from dataclasses import dataclass, field
from decimal import ROUND_CEILING, Decimal

from app.services.contracts import (
    Meal,
    MenuEntry,
    MenuEntryIngredient,
    MenuRequest,
    Portion,
    Recipe,
)
from app.services.planner.repeat_checks import (
    REPEATED_MEALS,
    portion_days,
    repeat_source_day,
    repeated_day_slots,
)

_ZERO = Decimal(0)


@dataclass
class TwoDaysOutcome:
    """Итог раскладки «готовить на два дня» (для диагностики)."""

    entries: list[MenuEntry] = field(default_factory=list)
    duplicated: int = 0
    skipped: list[str] = field(default_factory=list)


def scaled_total_within_rules(
    recipe: Recipe, total: Decimal, *, scalable: bool | None = None,
) -> bool:
    """Масштаб для суммарных порций `total` допустим правилами рецепта.

    Как в `portions.build_entry`: для scalable-рецепта `scale = total / base`,
    для неscalable — `ceil(total / base)`. `scalable` — явное ограничение
    (например, копия записи не может менять вид масштаба рецепта).
    """
    base = recipe.base_servings
    if base is None or base <= _ZERO or total <= _ZERO:
        return False
    rules = recipe.scale_rules
    if scalable is None:
        scalable = rules is None or rules.scalable
    ratio = total / base
    scale = ratio if scalable else ratio.to_integral_value(rounding=ROUND_CEILING)
    if rules is not None and (scale < rules.min or scale > rules.max):
        return False
    return not (rules is not None and not rules.scalable and scale != scale.to_integral_value())


def build_entry_with_scale(
    base_entry: MenuEntry, recipe: Recipe, day: int, meal: Meal, total: Decimal,
    slot_index: int, *, scalable: bool | None = None,
) -> MenuEntry | None:
    """Копия записи на другой день с новым суммарным масштабом.

    Порции участников масштабируются пропорционально (`total / S`), КБЖУ и
    граммы — по рецепту (`per_portion.scaled`), ингредиенты — `quantity * scale`.
    Масштаб и `cooked_servings` — как в `portions.build_entry`: scalable →
    `scale = total / base`, `cooked = total`; иначе `scale = ceil(total / base)`,
    `cooked = scale * base`. Если масштаб вне правил рецепта — None.
    """
    base_servings = recipe.base_servings
    per_portion = recipe.nutrition.per_portion
    if base_servings is None or base_servings <= _ZERO or per_portion is None:
        return None
    portions = base_entry.portions or []
    current = sum((portion.servings for portion in portions), _ZERO)
    if current <= _ZERO or total <= _ZERO:
        return None
    rules = recipe.scale_rules
    if scalable is None:
        scalable = rules is None or rules.scalable
    if not scaled_total_within_rules(recipe, total, scalable=scalable):
        return None
    if scalable:
        scale = total / base_servings
        cooked = total
    else:
        scale = (total / base_servings).to_integral_value(rounding=ROUND_CEILING)
        cooked = scale * base_servings
    factor = total / current
    new_portions = [
        Portion(
            member_id=portion.member_id,
            servings=portion.servings * factor,
            weight_g=(
                portion.servings * factor * recipe.portion_weight_g
                if recipe.portion_weight_g is not None else None
            ),
            nutrients=per_portion.scaled(portion.servings * factor),
        )
        for portion in portions
    ]
    unused = max(cooked - total, _ZERO)
    ingredients = [
        MenuEntryIngredient(
            ingredient_id=item.ingredient_id,
            quantity=item.quantity * scale,
            unit=item.unit,
        )
        for item in recipe.ingredients
    ]
    return base_entry.model_copy(update={
        "day": day,
        "meal": meal,
        "slot_index": slot_index,
        "recipe_scale": scale,
        "cooked_servings": cooked,
        "unused_servings": unused,
        "portions": new_portions,
        "ingredients": ingredients,
    })


def two_days_total(
    recipe: Recipe, source_total: Decimal, request: MenuRequest,
) -> Decimal | None:
    """Суммарные порции слота-источника для повтора на следующий день.

    Каждый день (источник и повтор) получает порции дня-источника; `cook_servings`
    — мягкое предпочтение P2-02 и не задаёт жёсткое число порций. Продукты
    обоих дней складываются в общем списке покупок. None — масштаб вне правил
    рецепта.
    """
    del request
    return source_total if scaled_total_within_rules(recipe, source_total) else None


def duplicate_two_days(
    entries: Iterable[MenuEntry],
    request: MenuRequest,
    recipes: dict[int, Recipe],
    *,
    final: bool = True,
) -> TwoDaysOutcome:
    """Раскладка «готовить на два дня»: копии слотов дня N на день N+1.

    `final=True` (итоговое меню/черновик) — день-повтор получает тот же рецепт
    и порции дня-источника, пересчитанные по канону рецепта (масштаб,
    `cooked_servings`, КБЖУ и ингредиенты — `build_entry_with_scale`).
    Если масштаб рецепта этого не позволяет — слот не дублируется и попадает
    в `skipped` (черновик остаётся неполным, ошибка — `empty_slot`).

    `final=False` (промежуточная оценка в поиске) — копия записи как есть,
    без проверки масштаба: поиск проверяет только совместимость
    вкусов/калорий, чтобы не отбрасывать варианты из-за границы масштаба.
    """
    outcome = TwoDaysOutcome(entries=list(entries))
    if not request.cook_two_days:
        return outcome
    for meal, slot_index in request.slot_specs():
        if meal not in REPEATED_MEALS:
            continue
        for day in request.planned_days():
            if day + 1 >= request.duration_days:
                continue
            _duplicate_slot(outcome, request, recipes, day, meal, slot_index, final=final)
    outcome.entries = order_entries(outcome.entries, request)
    return outcome


def order_entries(entries: list[MenuEntry], request: MenuRequest) -> list[MenuEntry]:
    """Детерминированный порядок записей: день → роли дня (`slot_specs`).

    Нужен, чтобы день N+1 шёл сразу после дня N (в порядке приёмов дня),
    а не в хвосте списка, как добавляются дубли.
    """
    order = {spec: index for index, spec in enumerate(request.slot_specs())}
    return sorted(
        entries, key=lambda entry: (entry.day, order.get((entry.meal, entry.slot_index), 0))
    )


def _duplicate_slot(
    outcome: TwoDaysOutcome,
    request: MenuRequest,
    recipes: dict[int, Recipe],
    day: int,
    meal: Meal,
    slot_index: int,
    *,
    final: bool,
) -> None:
    entries = outcome.entries
    target = (day + 1, meal, slot_index)
    entries = [entry for entry in entries if (entry.day, entry.meal, entry.slot_index) != target]
    source = next(
        (entry for entry in entries
         if entry.day == day and entry.meal == meal and entry.slot_index == slot_index),
        None,
    )
    if source is None or source.recipe_id is None:
        outcome.entries = entries
        return
    if not final:
        outcome.duplicated += 1
        outcome.entries = [*entries, source.model_copy(update={"day": day + 1})]
        return
    recipe = recipes.get(source.recipe_id)
    if recipe is None:
        outcome.skipped.append(f"{day + 1}:{meal}:{slot_index}:{source.recipe_id}")
        outcome.entries = entries
        return
    source_total = sum((portion.servings for portion in source.portions or []), _ZERO)
    total = two_days_total(recipe, source_total, request)
    if total is None:
        outcome.skipped.append(f"{day + 1}:{meal}:{slot_index}:{source.recipe_id}")
        outcome.entries = entries
        return
    copy = build_entry_with_scale(source, recipe, day + 1, meal, total, slot_index)
    if copy is None:
        outcome.skipped.append(f"{day + 1}:{meal}:{slot_index}:{source.recipe_id}")
        outcome.entries = entries
        return
    outcome.duplicated += 1
    outcome.entries = [*entries, copy]


# Экспорт для удобства импорта из валидатора/поиска.
__all__ = [
    "REPEATED_MEALS",
    "TwoDaysOutcome",
    "build_entry_with_scale",
    "duplicate_two_days",
    "order_entries",
    "portion_days",
    "repeat_source_day",
    "repeated_day_slots",
    "scaled_total_within_rules",
    "two_days_total",
]
