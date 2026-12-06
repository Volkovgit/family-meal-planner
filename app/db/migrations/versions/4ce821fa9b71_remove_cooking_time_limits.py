"""Remove cooking-time policy from saved profiles, requests and plan snapshots.

Revision ID: 4ce821fa9b71
Revises: 26310eb35f1a
"""
from __future__ import annotations

from alembic import op

revision: str = "4ce821fa9b71"
down_revision: str | None = "26310eb35f1a"
branch_labels: str | None = None
depends_on: str | None = None


def upgrade() -> None:
    for table in ("family_profile", "week_requests"):
        op.execute(
            f"UPDATE {table} SET document_json = json_remove(document_json, "
            "'$.max_total_min_per_cook', '$.max_active_min_per_day')"
        )
    op.execute(
        "UPDATE plans SET snapshot_json = json_remove(snapshot_json, "
        "'$.request_snapshot.max_total_min_per_cook', "
        "'$.request_snapshot.max_active_min_per_day')"
    )
    op.execute(
        "UPDATE plans SET snapshot_json = json_set(snapshot_json, "
        "'$.issues', json('[]'), '$.validation', NULL) "
        "WHERE json_extract(snapshot_json, '$.kind') = 'draft'"
    )


def downgrade() -> None:
    raise RuntimeError(
        "Удалённые пользовательские лимиты времени восстановить нельзя. "
        "Для отката нужны резервная копия и предыдущая версия приложения."
    )
