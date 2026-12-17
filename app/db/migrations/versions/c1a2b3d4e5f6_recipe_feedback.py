"""Локальные оценки рецептов в сессии без авторизации.

Revision ID: c1a2b3d4e5f6
Revises: 8b1f4c2d7a90
"""
from __future__ import annotations

import sqlalchemy as sa
from alembic import op

revision: str = "c1a2b3d4e5f6"
down_revision: str | None = "8b1f4c2d7a90"
branch_labels: str | None = None
depends_on: str | None = None


def upgrade() -> None:
    op.create_table(
        "recipe_feedback",
        sa.Column("session_id", sa.Text(), primary_key=True, nullable=False),
        sa.Column(
            "recipe_id", sa.Integer(), sa.ForeignKey("recipes.id"), primary_key=True,
            nullable=False,
        ),
        sa.Column("verdict", sa.Text(), nullable=False),
        sa.Column("updated_at", sa.Text(), nullable=False),
        sa.CheckConstraint("verdict IN ('like','dislike')"),
    )
    op.create_index("idx_feedback_recipe", "recipe_feedback", ["recipe_id"])


def downgrade() -> None:
    op.drop_index("idx_feedback_recipe", table_name="recipe_feedback")
    op.drop_table("recipe_feedback")
