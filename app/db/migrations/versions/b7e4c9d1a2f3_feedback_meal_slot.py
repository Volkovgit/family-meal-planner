"""Привязать оценки рецептов к приёму пищи (завтрак/обед/ужин/перекус).

Revision ID: b7e4c9d1a2f3
Revises: a9c1e2f3b4d5
"""
from __future__ import annotations

import sqlalchemy as sa
from alembic import op

revision: str = "b7e4c9d1a2f3"
down_revision: str | None = "a9c1e2f3b4d5"
branch_labels: str | None = None
depends_on: str | None = None

_SLOT_CHECK = "meal_slot IN ('any','zavtrak','obed','uzhin','perekus')"


def upgrade() -> None:
    # SQLite не умеет добавлять колонку в составной PK: пересобираем таблицу.
    op.create_table(
        "recipe_feedback_new",
        sa.Column("session_id", sa.Text(), primary_key=True, nullable=False),
        sa.Column(
            "recipe_id", sa.Integer(), sa.ForeignKey("recipes.id"), primary_key=True,
            nullable=False,
        ),
        sa.Column(
            "meal_slot", sa.Text(), primary_key=True, nullable=False,
            server_default=sa.text("'any'"),
        ),
        sa.Column("verdict", sa.Text(), nullable=False),
        sa.Column("updated_at", sa.Text(), nullable=False),
        sa.CheckConstraint("verdict IN ('like','dislike')"),
        sa.CheckConstraint(_SLOT_CHECK),
    )
    op.execute(
        "INSERT INTO recipe_feedback_new (session_id, recipe_id, meal_slot, verdict, updated_at)"
        " SELECT session_id, recipe_id, 'any', verdict, updated_at FROM recipe_feedback"
    )
    op.drop_index("idx_feedback_recipe", table_name="recipe_feedback")
    op.drop_table("recipe_feedback")
    op.rename_table("recipe_feedback_new", "recipe_feedback")
    op.create_index("idx_feedback_recipe", "recipe_feedback", ["recipe_id"])


def downgrade() -> None:
    connection = op.get_bind()
    scoped = connection.scalar(sa.text(
        "SELECT COUNT(*) FROM recipe_feedback WHERE meal_slot <> 'any'"
    )) or 0
    if scoped:
        raise RuntimeError(
            "Оценки по отдельным приёмам пищи несовместимы с предыдущей версией "
            "приложения. Для отката восстановите резервную копию, созданную "
            "перед миграцией."
        )
    op.create_table(
        "recipe_feedback_old",
        sa.Column("session_id", sa.Text(), primary_key=True, nullable=False),
        sa.Column(
            "recipe_id", sa.Integer(), sa.ForeignKey("recipes.id"), primary_key=True,
            nullable=False,
        ),
        sa.Column("verdict", sa.Text(), nullable=False),
        sa.Column("updated_at", sa.Text(), nullable=False),
        sa.CheckConstraint("verdict IN ('like','dislike')"),
    )
    op.execute(
        "INSERT INTO recipe_feedback_old (session_id, recipe_id, verdict, updated_at)"
        " SELECT session_id, recipe_id, verdict, updated_at FROM recipe_feedback"
    )
    op.drop_index("idx_feedback_recipe", table_name="recipe_feedback")
    op.drop_table("recipe_feedback")
    op.rename_table("recipe_feedback_old", "recipe_feedback")
    op.create_index("idx_feedback_recipe", "recipe_feedback", ["recipe_id"])
