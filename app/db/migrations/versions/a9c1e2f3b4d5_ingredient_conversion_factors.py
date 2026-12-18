"""Заполнить справочные коэффициенты пересчёта единиц у ингредиентов.

Меняются только документы уже существующих ингредиентов; отсутствующие id
пропускаются, поэтому миграция безопасна для неполных баз.

Revision ID: a9c1e2f3b4d5
Revises: c1a2b3d4e5f6
"""
from __future__ import annotations

import json

import sqlalchemy as sa
from alembic import op

revision: str = "a9c1e2f3b4d5"
down_revision: str | None = "c1a2b3d4e5f6"
branch_labels: str | None = None
depends_on: str | None = None

CONVERSIONS: dict[int, tuple[float, int | None]] = {
    4: (0.53, None),
    5: (1.05, 174),
    7: (0.65, 170),
    8: (0.51, 61),
    9: (0.68, 110),
    14: (1.2, None),
    17: (0.38, 900),
    39: (0.48, None),
    40: (0.75, 123),
    44: (0.42, 15),
    46: (0.63, 119),
    64: (0.48, None),
    66: (0.6, 40),
    117: (1.0, None),
    125: (0.48, None),
    126: (1.0, None),
    145: (1.0, None),
    152: (0.48, None),
    156: (0.42, None),
    164: (1.0, None),
    183: (0.35, None),
    191: (1.0, None),
}

SOURCE_NOTE = (
    "Коэффициенты пересчёта — округлённые справочные значения "
    "(порции USDA FoodData Central / типовые бытовые меры), "
    "не выводятся во время выполнения."
)


def upgrade() -> None:
    connection = op.get_bind()
    ingredients = sa.table("ingredients", sa.column("id"), sa.column("document_json"))
    for row in connection.execute(sa.select(ingredients)).mappings():
        values = CONVERSIONS.get(row["id"])
        if values is None:
            continue
        try:
            document = json.loads(row["document_json"])
        except (TypeError, ValueError):
            continue
        density, grams_per_piece = values
        document["density_g_per_ml"] = density
        document["grams_per_piece"] = grams_per_piece
        notes = document.get("source_notes")
        if isinstance(notes, str):
            if SOURCE_NOTE not in notes:
                document["source_notes"] = f"{notes.rstrip()} {SOURCE_NOTE}"
        else:
            document["source_notes"] = SOURCE_NOTE
        connection.execute(
            ingredients.update().where(ingredients.c.id == row["id"]).values(
                document_json=json.dumps(document, ensure_ascii=False),
            ),
        )


def downgrade() -> None:
    pass
