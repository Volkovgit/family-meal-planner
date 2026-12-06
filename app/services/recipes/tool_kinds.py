"""Классификация кухонных инструментов: оборудование и базовый инвентарь (E2E-01).

E2E-01: рецепты в `data/seed/*.json` требуют 38 `tool_id`, но пресеты на `/setup`
описывали лишь 12. Фильтр требовал весь набор инструментов, поэтому ни один
рецепт не проходил отбор. Решение: инвентарь (мерная посуда, нож, доска и т.п.)
считается доступным на любой кухне всегда, а в анкете выбирается только
оборудование (плита, духовка, кастрюля, мультиварка, …).

`TOOL_KINDS` — единый источник истины: значение `"equipment"` для оборудования,
`"inventory"` для базового инвентаря. Неизвестный id считается инвентарём
(чтобы не блокировать рецепт), но это сигнал о неполном справочнике: он пишется
в журнал и выводится в `mp doctor`.
"""
from __future__ import annotations

from app.log import get_logger

log = get_logger(__name__)

EQUIPMENT = "equipment"
INVENTORY = "inventory"

TOOL_KINDS: dict[str, str] = {
    # Оборудование: выбирается в анкете, определяет, какие блюда возможны.
    "oven": EQUIPMENT,
    "stove": EQUIPMENT,
    "pot": EQUIPMENT,
    "pan": EQUIPMENT,
    "blender": EQUIPMENT,
    "multicooker": EQUIPMENT,
    "microwave": EQUIPMENT,
    "broiler": EQUIPMENT,
    "food_processor": EQUIPMENT,
    "two_frying_pans": EQUIPMENT,
    # Базовый инвентарь: есть на любой кухне, не блокирует рецепт.
    "measuring_cup": INVENTORY,
    "measuring_spoons": INVENTORY,
    "kitchen_scale": INVENTORY,
    "mixing_spoon": INVENTORY,
    "lid": INVENTORY,
    "bowl": INVENTORY,
    "grater": INVENTORY,
    "spoon": INVENTORY,
    "slotted_spoon": INVENTORY,
    "spatula": INVENTORY,
    "knife": INVENTORY,
    "board": INVENTORY,
    "colander": INVENTORY,
    "can_opener": INVENTORY,
    "sieve": INVENTORY,
    "masher": INVENTORY,
    "draining_container": INVENTORY,
    "baking_tray": INVENTORY,
    "baking_sheet": INVENTORY,
    "foil": INVENTORY,
    "parchment": INVENTORY,
    "towel": INVENTORY,
    "paper_towel": INVENTORY,
    "serving_plate": INVENTORY,
    "airtight_container": INVENTORY,
    "cooling_rack": INVENTORY,
    "oven_gloves": INVENTORY,
    "refrigerator": INVENTORY,
    "food_thermometer": INVENTORY,
    "vegetable_brush": INVENTORY,
    "whisk": INVENTORY,
    "baking_dish": INVENTORY,
}

INVENTORY_TOOL_IDS: frozenset[str] = frozenset(
    tool_id for tool_id, kind in TOOL_KINDS.items() if kind == INVENTORY
)


def tool_kind(tool_id: str) -> str:
    """Тип инструмента: `"equipment"` или `"inventory"` (E2E-01).

    Неизвестный id не блокирует рецепт и считается инвентарём, но это
    предупреждение: классификацию нужно дополнить в `TOOL_KINDS`.
    """
    kind = TOOL_KINDS.get(tool_id)
    if kind is None:
        log.warning("инструмент без классификации: %s — считаем инвентарём", tool_id)
        return INVENTORY
    return kind


def unclassified_tool_ids(tool_ids: list[str] | set[str] | tuple[str, ...]) -> list[str]:
    """Отсортированный список id, для которых нет классификации в `TOOL_KINDS`."""
    return sorted({tool_id for tool_id in tool_ids if tool_id not in TOOL_KINDS})
