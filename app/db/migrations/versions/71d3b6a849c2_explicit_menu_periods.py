"""Store explicit calendar periods in requests without rewriting menu history.

Revision ID: 71d3b6a849c2
Revises: 4ce821fa9b71
"""
from __future__ import annotations

import json
from datetime import date

import sqlalchemy as sa
from alembic import op

revision: str = "71d3b6a849c2"
down_revision: str | None = "4ce821fa9b71"
branch_labels: str | None = None
depends_on: str | None = None


def upgrade() -> None:
    connection = op.get_bind()
    requests = sa.table("week_requests", sa.column("id"), sa.column("week_key"), sa.column("document_json"))
    for row in connection.execute(sa.select(requests)).mappings():
        document = json.loads(row["document_json"])
        if "start_date" not in document:
            year, week = row["week_key"].split("-W")
            document["start_date"] = date.fromisocalendar(int(year), int(week), 1).isoformat()
            document["duration_days"] = 7
        document["schema_version"] = 3
        connection.execute(
            requests.update().where(requests.c.id == row["id"]).values(
                document_json=json.dumps(document, ensure_ascii=False),
            ),
        )


def downgrade() -> None:
    raise RuntimeError(
        "Меню на 31 день несовместимы с предыдущей версией приложения. "
        "Для отката восстановите резервную копию, созданную перед миграцией."
    )
