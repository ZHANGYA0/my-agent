"""Add artifact correlation and disposable metadata projections.

Revision ID: 0006
Revises: 0005
"""

from __future__ import annotations

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0006"
down_revision: str | None = "0005"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    with op.batch_alter_table("agent_events") as batch:
        batch.add_column(sa.Column("artifact_id", sa.String(length=80), nullable=True))
        batch.create_index("ix_agent_events_artifact_id", ["artifact_id"], unique=False)
    op.create_table(
        "artifact_projections",
        sa.Column("artifact_id", sa.String(80), primary_key=True),
        sa.Column("sha256", sa.String(64), nullable=False),
        sa.Column("total_bytes", sa.Integer(), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
    )
    op.create_table(
        "artifact_reference_projections",
        sa.Column("event_id", sa.String(36), primary_key=True),
        sa.Column("artifact_id", sa.String(80), nullable=False),
        sa.Column("conversation_id", sa.String(36), nullable=False),
        sa.Column("run_id", sa.String(36), nullable=False),
        sa.Column("source_call_id", sa.String(160), nullable=True),
        sa.Column("source_kind", sa.String(40), nullable=False),
        sa.Column("filename", sa.String(500), nullable=False),
        sa.Column("media_type", sa.String(160), nullable=False),
        sa.Column("sensitivity", sa.String(20), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
    )
    op.create_index(
        "ix_artifact_reference_projections_artifact_id",
        "artifact_reference_projections",
        ["artifact_id"],
    )
    op.create_index(
        "ix_artifact_reference_projections_conversation_id",
        "artifact_reference_projections",
        ["conversation_id"],
    )
    op.create_index(
        "ix_artifact_reference_projections_run_id",
        "artifact_reference_projections",
        ["run_id"],
    )


def downgrade() -> None:
    op.drop_index(
        "ix_artifact_reference_projections_run_id",
        table_name="artifact_reference_projections",
    )
    op.drop_index(
        "ix_artifact_reference_projections_conversation_id",
        table_name="artifact_reference_projections",
    )
    op.drop_index(
        "ix_artifact_reference_projections_artifact_id",
        table_name="artifact_reference_projections",
    )
    op.drop_table("artifact_reference_projections")
    op.drop_table("artifact_projections")
    with op.batch_alter_table("agent_events") as batch:
        batch.drop_index("ix_agent_events_artifact_id")
        batch.drop_column("artifact_id")
