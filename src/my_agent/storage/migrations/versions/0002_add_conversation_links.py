"""Add durable conversation and parent-run links.

Revision ID: 0002
Revises: 0001
"""

from __future__ import annotations

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0002"
down_revision: str | None = "0001"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    # batch mode rebuilds the table on SQLite and uses ALTER TABLE on PostgreSQL.
    with op.batch_alter_table("agent_events") as batch:
        batch.add_column(sa.Column("conversation_id", sa.String(length=36), nullable=True))
        batch.add_column(sa.Column("parent_run_id", sa.String(length=36), nullable=True))

    # Every historical Phase 0 event is a one-run conversation.
    op.execute("UPDATE agent_events SET conversation_id = run_id WHERE conversation_id IS NULL")

    with op.batch_alter_table("agent_events") as batch:
        batch.alter_column(
            "conversation_id",
            existing_type=sa.String(length=36),
            nullable=False,
        )
        batch.create_index("ix_agent_events_conversation_id", ["conversation_id"], unique=False)
        batch.create_index("ux_agent_events_parent_run_id", ["parent_run_id"], unique=True)


def downgrade() -> None:
    with op.batch_alter_table("agent_events") as batch:
        batch.drop_index("ux_agent_events_parent_run_id")
        batch.drop_index("ix_agent_events_conversation_id")
        batch.drop_column("parent_run_id")
        batch.drop_column("conversation_id")
