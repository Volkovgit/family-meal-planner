"""Жалобы на состав рецептов: сообщения с карточек для администратора (P2-12).

Revision ID: d2e3f4a5b6c7
Revises: b7e4c9d1a2f3
"""
from __future__ import annotations

import sqlalchemy as sa
from alembic import op

revision: str = "d2e3f4a5b6c7"
down_revision: str | None = "b7e4c9d1a2f3"
branch_labels: str | None = None
depends_on: str | None = None


def upgrade() -> None:
    op.create_table(
        "recipe_reports",
        sa.Column("id", sa.Integer(), primary_key=True, nullable=False),
        sa.Column("recipe_id", sa.Integer(), sa.ForeignKey("recipes.id"), nullable=False),
        sa.Column("session_id", sa.Text(), nullable=False),
        sa.Column("status", sa.Text(), nullable=False, server_default="new"),
        sa.Column("created_at", sa.Text(), nullable=False),
        sa.Column("document_json", sa.Text(), nullable=False),
        sa.CheckConstraint("status IN ('new','seen','resolved')"),
    )
    op.create_index(
        "idx_recipe_reports_recipe", "recipe_reports", ["recipe_id", "created_at"]
    )


def downgrade() -> None:
    op.drop_index("idx_recipe_reports_recipe", table_name="recipe_reports")
    op.drop_table("recipe_reports")
