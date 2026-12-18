"""Отметки «приготовлено» для страницы «Сегодня» (P2-08).

Revision ID: e3f4a5b6c7d8
Revises: d2e3f4a5b6c7
"""
from __future__ import annotations

import sqlalchemy as sa
from alembic import op

revision: str = "e3f4a5b6c7d8"
down_revision: str | None = "d2e3f4a5b6c7"
branch_labels: str | None = None
depends_on: str | None = None


def upgrade() -> None:
    op.create_table(
        "cooked_marks",
        sa.Column("id", sa.Integer(), primary_key=True, nullable=False),
        sa.Column("plan_id", sa.Integer(), sa.ForeignKey("plans.id"), nullable=False),
        sa.Column("day", sa.Integer(), nullable=False),
        sa.Column("meal", sa.Text(), nullable=False),
        sa.Column("slot_index", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("session_id", sa.Text(), nullable=False),
        sa.Column("cooked_at", sa.Text(), nullable=False),
        sa.Column("document_json", sa.Text(), nullable=False),
        sa.CheckConstraint("day >= 0 AND day <= 30"),
        sa.CheckConstraint("meal IN ('zavtrak','obed','uzhin','priem','perekus')"),
        sa.CheckConstraint("slot_index >= 0 AND slot_index <= 3"),
        sa.UniqueConstraint(
            "plan_id", "day", "meal", "slot_index", "session_id",
            name="uq_cooked_marks_slot_session",
        ),
    )
    op.create_index(
        "idx_cooked_marks_plan_day", "cooked_marks", ["plan_id", "day"]
    )


def downgrade() -> None:
    op.drop_index("idx_cooked_marks_plan_day", table_name="cooked_marks")
    op.drop_table("cooked_marks")
