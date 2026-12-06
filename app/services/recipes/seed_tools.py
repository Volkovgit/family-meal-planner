"""Справочник инструментов и преднаборы кухни (04 §2).

Преднаборы — явные списки Tool.id: видимый состав, ничего не добавляется скрыто.
В преднаборы входит только оборудование: базовый инвентарь (нож, доска, мерная
посуда и т.п.) считается доступным всегда и в анкете не выбирается (E2E-01).
"""
from __future__ import annotations

from typing import Literal

from sqlalchemy.orm import Session

from app.db.models import ToolRow
from app.log import get_logger
from app.services.contracts import Tool
from app.services.recipes.tool_kinds import INVENTORY, tool_kind

log = get_logger(__name__)


def _tool(tool_id: str, name: str, kind: Literal["appliance", "utensil"]) -> Tool:
    """Собрать Tool, выставив `usage` по единой классификации (E2E-01)."""
    return Tool(
        id=tool_id, name=name, kind=kind,
        usage="inventory" if tool_kind(tool_id) == INVENTORY else "equipment",
    )


SEED_TOOLS: list[Tool] = [
    # Оборудование — выбирается в анкете.
    _tool("oven", "Духовка", "appliance"),
    _tool("stove", "Плита", "appliance"),
    _tool("multicooker", "Мультиварка", "appliance"),
    _tool("microwave", "Микроволновка", "appliance"),
    _tool("blender", "Блендер", "appliance"),
    _tool("broiler", "Гриль", "appliance"),
    _tool("pot", "Кастрюля", "utensil"),
    _tool("pan", "Сковорода", "utensil"),
    _tool("two_frying_pans", "Две сковороды", "utensil"),
    # Базовый инвентарь — доступен всегда.
    _tool("knife", "Нож", "utensil"),
    _tool("board", "Доска разделочная", "utensil"),
    _tool("baking_dish", "Форма для запекания", "utensil"),
    _tool("whisk", "Венчик", "utensil"),
    _tool("colander", "Дуршлаг", "utensil"),
    _tool("sieve", "Сито", "utensil"),
    _tool("measuring_cup", "Мерный стакан", "utensil"),
    _tool("measuring_spoons", "Мерные ложки", "utensil"),
    _tool("kitchen_scale", "Кухонные весы", "utensil"),
    _tool("mixing_spoon", "Ложка для смешивания", "utensil"),
    _tool("lid", "Крышка", "utensil"),
    _tool("bowl", "Миска", "utensil"),
    _tool("grater", "Тёрка", "utensil"),
    _tool("spoon", "Ложка", "utensil"),
    _tool("slotted_spoon", "Шумовка", "utensil"),
    _tool("spatula", "Лопатка", "utensil"),
    _tool("masher", "Толкушка", "utensil"),
    _tool("draining_container", "Контейнер для слива", "utensil"),
    _tool("can_opener", "Консервный нож", "utensil"),
    _tool("baking_tray", "Противень", "utensil"),
    _tool("baking_sheet", "Противень для выпечки", "utensil"),
    _tool("foil", "Фольга", "utensil"),
    _tool("parchment", "Пергамент", "utensil"),
    _tool("towel", "Полотенце", "utensil"),
    _tool("paper_towel", "Бумажное полотенце", "utensil"),
    _tool("serving_plate", "Сервировочная тарелка", "utensil"),
    _tool("airtight_container", "Герметичный контейнер", "utensil"),
    _tool("cooling_rack", "Решётка для остывания", "utensil"),
    _tool("oven_gloves", "Рукавицы для духовки", "utensil"),
    _tool("refrigerator", "Холодильник", "appliance"),
]

SEED_TOOL_PRESETS: dict[str, list[str]] = {
    "Базовая кухня": ["stove", "pot", "pan"],
    "С духовкой": ["oven", "stove", "pot", "pan", "multicooker"],
    "Минимум": ["stove", "pan"],
}


def seed(session: Session) -> list[Tool]:
    """Идемпотентно залить справочник инструментов. Возвращает полный список."""
    added = 0
    for tool in SEED_TOOLS:
        if session.get(ToolRow, tool.id) is None:
            session.add(
                ToolRow(id=tool.id, name=tool.name, document_json=tool.model_dump_json())
            )
            added += 1
    session.flush()
    log.info("seed tools: добавлено %s из %s", added, len(SEED_TOOLS))
    return list(SEED_TOOLS)
