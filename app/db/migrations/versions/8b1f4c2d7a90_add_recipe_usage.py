"""Журнал использования рецептов: событие на пару (план, рецепт).

Revision ID: 8b1f4c2d7a90
Revises: 71d3b6a849c2
"""
from __future__ import annotations

import sqlalchemy as sa
from alembic import op

revision: str = "8b1f4c2d7a90"
down_revision: str | None = "71d3b6a849c2"
branch_labels: str | None = None
depends_on: str | None = None


def upgrade() -> None:
    op.create_table(
        "recipe_usage",
        sa.Column("id", sa.Integer(), primary_key=True, nullable=False),
        sa.Column("recipe_id", sa.Integer(), sa.ForeignKey("recipes.id"), nullable=False),
        sa.Column("plan_id", sa.Integer(), sa.ForeignKey("plans.id"), nullable=False),
        sa.Column("week_key", sa.Text(), nullable=False),
        sa.Column("used_at", sa.Text(), nullable=False),
        sa.Column("servings", sa.Text(), nullable=False),
        sa.UniqueConstraint("plan_id", "recipe_id", name="uq_usage_plan_recipe"),
    )
    op.create_index("idx_usage_recipe", "recipe_usage", ["recipe_id", "used_at"])


def downgrade() -> None:
    op.drop_index("idx_usage_recipe", table_name="recipe_usage")
    op.drop_table("recipe_usage")
