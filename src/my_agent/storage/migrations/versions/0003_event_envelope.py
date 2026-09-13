"""Add causal event links and conservative sensitivity labels.

Revision ID: 0003
Revises: 0002
"""

from __future__ import annotations

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0003"
down_revision: str | None = "0002"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    with op.batch_alter_table("agent_events") as batch:
        batch.add_column(sa.Column("parent_event_id", sa.String(length=36), nullable=True))
        batch.add_column(sa.Column("sensitivity", sa.String(length=20), nullable=True))

    connection = op.get_bind()
    metadata = sa.MetaData()
    events = sa.Table("agent_events", metadata, autoload_with=connection)
    rows = connection.execute(
        sa.select(
            events.c.run_id,
            events.c.sequence,
            events.c.id,
            events.c.conversation_id,
            events.c.parent_run_id,
        ).order_by(events.c.run_id, events.c.sequence)
    ).mappings()
    by_run: dict[str, list[dict[str, object]]] = {}
    for row in rows:
        by_run.setdefault(str(row["run_id"]), []).append(dict(row))

    for run_id, run_events in by_run.items():
        for index, event in enumerate(run_events):
            parent_event_id: str | None = None
            if index:
                parent_event_id = str(run_events[index - 1]["id"])
            elif event["parent_run_id"] is not None:
                parent_events = by_run.get(str(event["parent_run_id"]))
                if parent_events:
                    parent_event_id = str(parent_events[-1]["id"])
            connection.execute(
                events.update()
                .where(events.c.run_id == run_id)
                .where(events.c.sequence == event["sequence"])
                .values(parent_event_id=parent_event_id, sensitivity="sensitive")
            )

    with op.batch_alter_table("agent_events") as batch:
        batch.alter_column(
            "sensitivity",
            existing_type=sa.String(length=20),
            nullable=False,
        )
        batch.create_index("ux_agent_events_parent_event_id", ["parent_event_id"], unique=True)


def downgrade() -> None:
    with op.batch_alter_table("agent_events") as batch:
        batch.drop_index("ux_agent_events_parent_event_id")
        batch.drop_column("sensitivity")
        batch.drop_column("parent_event_id")
