"""Add disposable Phase 1 query projections.

Revision ID: 0005
Revises: 0004
"""

from __future__ import annotations

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0005"
down_revision: str | None = "0004"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.create_table(
        "run_projections",
        sa.Column("run_id", sa.String(36), primary_key=True),
        sa.Column("conversation_id", sa.String(36), nullable=False),
        sa.Column("status", sa.String(24), nullable=False),
        sa.Column("operation", sa.String(40), nullable=False),
        sa.Column("model", sa.String(160), nullable=False),
        sa.Column("last_sequence", sa.Integer(), nullable=False),
        sa.Column("output", sa.Text(), nullable=True),
        sa.Column("error", sa.Text(), nullable=True),
        sa.Column("started_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
    )
    op.create_index("ix_run_projections_conversation_id", "run_projections", ["conversation_id"])
    op.create_table(
        "message_projections",
        sa.Column("event_id", sa.String(36), primary_key=True),
        sa.Column("conversation_id", sa.String(36), nullable=False),
        sa.Column("run_id", sa.String(36), nullable=False),
        sa.Column("role", sa.String(20), nullable=False),
        sa.Column("content", sa.Text(), nullable=False),
        sa.Column("sensitivity", sa.String(20), nullable=False),
        sa.Column("occurred_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("visible", sa.Boolean(), nullable=False),
        sa.Column("excluded", sa.Boolean(), nullable=False),
    )
    op.create_index(
        "ix_message_projections_conversation_id",
        "message_projections",
        ["conversation_id"],
    )
    op.create_index("ix_message_projections_run_id", "message_projections", ["run_id"])
    op.create_table(
        "tool_call_projections",
        sa.Column("run_id", sa.String(36), primary_key=True),
        sa.Column("call_id", sa.String(160), primary_key=True),
        sa.Column("conversation_id", sa.String(36), nullable=False),
        sa.Column("name", sa.String(160), nullable=False),
        sa.Column("status", sa.String(24), nullable=False),
        sa.Column("risk_level", sa.String(20), nullable=True),
        sa.Column("arguments", sa.JSON(), nullable=False),
        sa.Column("output", sa.Text(), nullable=True),
        sa.Column("started_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
    )
    op.create_index(
        "ix_tool_call_projections_conversation_id",
        "tool_call_projections",
        ["conversation_id"],
    )
    op.create_table(
        "approval_projections",
        sa.Column("approval_id", sa.String(36), primary_key=True),
        sa.Column("run_id", sa.String(36), nullable=False),
        sa.Column("conversation_id", sa.String(36), nullable=False),
        sa.Column("call_id", sa.String(160), nullable=False),
        sa.Column("stage", sa.String(24), nullable=False),
        sa.Column("status", sa.String(24), nullable=False),
        sa.Column("action_digest", sa.String(64), nullable=True),
        sa.Column("preview", sa.JSON(), nullable=True),
        sa.Column("requested_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("decided_at", sa.DateTime(timezone=True), nullable=True),
    )
    op.create_index("ix_approval_projections_run_id", "approval_projections", ["run_id"])
    op.create_index(
        "ix_approval_projections_conversation_id",
        "approval_projections",
        ["conversation_id"],
    )
    op.create_table(
        "eval_record_projections",
        sa.Column("record_id", sa.String(36), primary_key=True),
        sa.Column("attempt_id", sa.String(36), nullable=False, unique=True),
        sa.Column("task_id", sa.String(240), nullable=False),
        sa.Column("task_version", sa.Integer(), nullable=False),
        sa.Column("source_run_id", sa.String(36), nullable=False),
        sa.Column("final_status", sa.String(24), nullable=False),
        sa.Column("grader_passed", sa.Boolean(), nullable=False),
        sa.Column("duration_ms", sa.Float(), nullable=False),
        sa.Column("input_tokens", sa.Integer(), nullable=False),
        sa.Column("output_tokens", sa.Integer(), nullable=False),
        sa.Column("cost_usd", sa.Float(), nullable=True),
        sa.Column("payload", sa.JSON(), nullable=False),
        sa.Column("recorded_at", sa.DateTime(timezone=True), nullable=False),
    )
    op.create_index("ix_eval_record_projections_task_id", "eval_record_projections", ["task_id"])
    op.create_index(
        "ix_eval_record_projections_source_run_id",
        "eval_record_projections",
        ["source_run_id"],
    )
    op.create_table(
        "projection_cursors",
        sa.Column("run_id", sa.String(36), primary_key=True),
        sa.Column("last_sequence", sa.Integer(), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
    )


def downgrade() -> None:
    op.drop_table("projection_cursors")
    op.drop_index("ix_eval_record_projections_source_run_id", table_name="eval_record_projections")
    op.drop_index("ix_eval_record_projections_task_id", table_name="eval_record_projections")
    op.drop_table("eval_record_projections")
    op.drop_index("ix_approval_projections_conversation_id", table_name="approval_projections")
    op.drop_index("ix_approval_projections_run_id", table_name="approval_projections")
    op.drop_table("approval_projections")
    op.drop_index("ix_tool_call_projections_conversation_id", table_name="tool_call_projections")
    op.drop_table("tool_call_projections")
    op.drop_index("ix_message_projections_run_id", table_name="message_projections")
    op.drop_index("ix_message_projections_conversation_id", table_name="message_projections")
    op.drop_table("message_projections")
    op.drop_index("ix_run_projections_conversation_id", table_name="run_projections")
    op.drop_table("run_projections")
