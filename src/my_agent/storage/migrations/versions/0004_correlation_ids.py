"""Add model-call and approval correlation ids.

Revision ID: 0004
Revises: 0003
"""

from __future__ import annotations

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0004"
down_revision: str | None = "0003"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    # 历史事件保持 NULL; Reducer 按原事件 ID 生成稳定兼容投影, 避免伪造历史事实。
    with op.batch_alter_table("agent_events") as batch:
        batch.add_column(sa.Column("model_call_id", sa.String(length=36), nullable=True))
        batch.add_column(sa.Column("approval_id", sa.String(length=36), nullable=True))
        batch.create_index("ix_agent_events_model_call_id", ["model_call_id"], unique=False)
        batch.create_index("ix_agent_events_approval_id", ["approval_id"], unique=False)


def downgrade() -> None:
    with op.batch_alter_table("agent_events") as batch:
        batch.drop_index("ix_agent_events_approval_id")
        batch.drop_index("ix_agent_events_model_call_id")
        batch.drop_column("approval_id")
        batch.drop_column("model_call_id")
