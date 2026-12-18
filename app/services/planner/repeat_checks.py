"""Проверка совпадения дней-повторов «готовить на два дня» (P2-03).

Вынесена в отдельный модуль, чтобы `validate.py` и `two_days.py` не
импортировали друг друга: проверка нужна валидатору, а раскладка — поиску
и сервису. Модуль не знает про БД, сети и оценочные функции.
"""
from __future__ import annotations

from decimal import Decimal

from app.services.contracts import Meal, MenuEntry, MenuRequest

# Роли слотов, которые повторяются на следующий день при «готовить на два дня»:
# обед, ужин, дополнительные приёмы и перекусы. Завтрак каждый день свой.
REPEATED_MEALS: frozenset[Meal] = frozenset({"obed", "uzhin", "priem", "perekus"})


def repeat_source_day(day: int, request: MenuRequest) -> int | None:
    """День-источник для повтора или None, если день подбирается отдельно."""
    if not request.cook_two_days or day % 2 == 0:
        return None
    return day - 1


def repeated_day_slots(request: MenuRequest) -> set[tuple[int, Meal, int]]:
    """Слоты дней-повторов, которые обязаны совпадать со слотом источника.

    Пустое множество, если флаг не включён. Завтрак в повтор не входит.
    """
    result: set[tuple[int, Meal, int]] = set()
    if not request.cook_two_days:
        return result
    for day in range(request.duration_days):
        if day % 2 == 0:
            continue
        for meal, slot_index in request.slot_specs():
            if meal in REPEATED_MEALS:
                result.add((day, meal, slot_index))
    return result


def portion_days(request: MenuRequest) -> Decimal:
    """Сколько дней закрывает запись дня-источника (всегда один день).

    «Готовить на два дня» не удваивает порции одного дня: повтор получает ту
    же норму порций, а `cook_servings` остаётся мягким предпочтением P2-02.
    Функция оставлена для единообразия проверок валидатора.
    """
    del request
    return Decimal(1)


def repeat_mismatch_reasons(
    source: MenuEntry, repeated: MenuEntry, request: MenuRequest,
) -> list[str]:
    """Почему день-повтор не совпадает со слотом источника (пусто — совпадает).

    Дни должны совпадать по рецепту и порциям участников: повтор получает
    ту же норму порций одного дня, что и день-источник.
    """
    if repeated.recipe_id != source.recipe_id:
        return ["другой рецепт"]
    source_portions = {
        portion.member_id: portion.servings for portion in source.portions or []
    }
    repeated_portions = {
        portion.member_id: portion.servings for portion in repeated.portions or []
    }
    if set(source_portions) != set(repeated_portions):
        return ["разный состав участников"]
    days = portion_days(request)
    for member_id, source_servings in source_portions.items():
        if source_servings != repeated_portions[member_id] * days:
            return [f"порции {member_id} не совпадают с днём-источником"]
    return []


def entries_with_repeats(
    entries: list[MenuEntry], request: MenuRequest,
) -> list[MenuEntry]:
    """Записи + копии дней-повторов (как есть; для валидации и оценки)."""
    if not request.cook_two_days:
        return list(entries)
    present = {(entry.day, entry.meal, entry.slot_index) for entry in entries}
    by_slot = {(entry.day, entry.meal, entry.slot_index): entry for entry in entries}
    result = list(entries)
    for meal, slot_index in request.slot_specs():
        if meal not in REPEATED_MEALS:
            continue
        for day in request.planned_days():
            source = by_slot.get((day, meal, slot_index))
            if source is None or source.recipe_id is None:
                continue
            if day + 1 >= request.duration_days or (day + 1, meal, slot_index) in present:
                continue
            result.append(source.model_copy(update={"day": day + 1}))
    return result
