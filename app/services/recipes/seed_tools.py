"""Справочник инструментов и преднаборы кухни (04 §2).

Преднаборы — явные списки Tool.id: видимый состав, ничего не добавляется скрыто.
"""
from __future__ import annotations

from sqlalchemy.orm import Session

from app.db.models import ToolRow
from app.log import get_logger
from app.services.contracts import Tool

log = get_logger(__name__)

SEED_TOOLS: list[Tool] = [
    Tool(id="oven", name="Духовка", kind="appliance"),
    Tool(id="stove", name="Плита", kind="appliance"),
    Tool(id="pot", name="Кастрюля", kind="utensil"),
    Tool(id="pan", name="Сковорода", kind="utensil"),
    Tool(id="blender", name="Блендер", kind="appliance"),
    Tool(id="knife", name="Нож", kind="utensil"),
    Tool(id="board", name="Доска разделочная", kind="utensil"),
    Tool(id="baking_dish", name="Форма для запекания", kind="utensil"),
    Tool(id="multicooker", name="Мультиварка", kind="appliance"),
    Tool(id="microwave", name="Микроволновка", kind="appliance"),
    Tool(id="whisk", name="Венчик", kind="utensil"),
    Tool(id="colander", name="Дуршлаг", kind="utensil"),
]

SEED_TOOL_PRESETS: dict[str, list[str]] = {
    "Базовая кухня": ["stove", "pot", "pan", "knife", "board", "colander"],
    "С духовкой": [
        "oven", "stove", "pot", "pan", "knife", "board",
        "baking_dish", "colander", "whisk",
    ],
    "Минимум": ["knife", "board", "pan"],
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
