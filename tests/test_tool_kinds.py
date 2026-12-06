"""Классификация инструментов «оборудование/инвентарь» (E2E-01)."""
from __future__ import annotations

import json
from pathlib import Path

import pytest

from app.services.contracts import Tool
from app.services.recipes.tool_kinds import (
    EQUIPMENT,
    INVENTORY,
    INVENTORY_TOOL_IDS,
    TOOL_KINDS,
    tool_kind,
    unclassified_tool_ids,
)

SEED_DIR = Path(__file__).resolve().parents[1] / "data" / "seed"
BUNDLES = (
    "household-rte-sample.json",
    "initial_breakfast.json",
    "initial_breakfast_extra.json",
    "initial_mains.json",
)


def _bundle_tool_ids() -> set[str]:
    ids: set[str] = set()
    for name in BUNDLES:
        payload = json.loads((SEED_DIR / name).read_text(encoding="utf-8"))
        for recipe in payload["recipes"]:
            ids.update(recipe.get("tool_ids") or [])
    return ids


def test_every_bundle_tool_id_is_classified() -> None:
    ids = _bundle_tool_ids()
    assert len(ids) == 38
    assert unclassified_tool_ids(ids) == []
    assert ids <= set(TOOL_KINDS)


def test_equipment_and_inventory_sets_are_disjoint_and_cover_bundles() -> None:
    equipment = {tool_id for tool_id, kind in TOOL_KINDS.items() if kind == EQUIPMENT}
    assert equipment == {
        "oven", "stove", "pot", "pan", "blender", "multicooker", "microwave",
        "broiler", "food_processor", "two_frying_pans",
    }
    assert not equipment & INVENTORY_TOOL_IDS
    assert equipment | INVENTORY_TOOL_IDS == set(TOOL_KINDS)


@pytest.mark.parametrize("tool_id", ["knife", "board", "measuring_cup", "whisk", "baking_dish"])
def test_common_utensils_are_inventory(tool_id: str) -> None:
    assert tool_kind(tool_id) == INVENTORY


@pytest.mark.parametrize("tool_id", ["oven", "stove", "pot", "pan", "multicooker"])
def test_appliances_are_equipment(tool_id: str) -> None:
    assert tool_kind(tool_id) == EQUIPMENT


def test_unknown_tool_is_inventory_with_warning(caplog: pytest.LogCaptureFixture) -> None:
    with caplog.at_level("WARNING"):
        assert tool_kind("mystery_gadget") == INVENTORY
    assert "без классификации" in caplog.text


def test_lists_unknown_tool_ids() -> None:
    assert unclassified_tool_ids(["oven", "mystery", "phantom", "knife"]) == ["mystery", "phantom"]


def test_legacy_tool_v1_without_usage_reads_as_equipment() -> None:
    legacy = '{"schema_version": 1, "id": "knife", "name": "Нож", "kind": "utensil"}'
    tool = Tool.model_validate_json(legacy)
    assert tool.usage == "equipment"
    assert tool.schema_version == 1


def test_tool_defaults_to_version_2_and_keeps_kind() -> None:
    tool = Tool(id="pan", name="Сковорода", kind="utensil", usage="equipment")
    assert tool.schema_version == 2
    assert tool.kind == "utensil"
    assert json.loads(tool.model_dump_json())["usage"] == "equipment"
