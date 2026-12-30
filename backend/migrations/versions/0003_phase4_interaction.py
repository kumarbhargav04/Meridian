"""Phase 4 interaction tables: browser_actions and browser_challenges.

Revision ID: 0003_phase4
Revises: 0002_phase3
Create Date: 2026-12-30
"""

from __future__ import annotations

from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op

revision: str = "0003_phase4"
down_revision: Union[str, None] = "0002_phase3"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.create_table(
        "browser_actions",
        sa.Column("id", sa.String(length="36"), nullable=False),
        sa.Column("task_id", sa.String(length="36"), nullable=False),
        sa.Column("page_id", sa.String(length="64"), nullable=True),
        sa.Column("action", sa.String(length="32"), nullable=False),
        sa.Column("risk_class", sa.String(length="16"), nullable=False),
        sa.Column("status", sa.String(length="24"), nullable=False),
        sa.Column("request_json", sa.JSON(), nullable=True),
        sa.Column("detail_json", sa.JSON(), nullable=True),
        sa.Column("error", sa.Text(), nullable=True),
        sa.Column("approval_id", sa.String(length="36"), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("finished_at", sa.DateTime(timezone=True), nullable=True),
        sa.ForeignKeyConstraint(
            ["task_id"], ["tasks.id"], name=op.f("fk_browser_actions_task_id_tasks"), ondelete="CASCADE"
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_browser_actions")),
    )
    op.create_index(op.f("ix_browser_actions_task_id"), "browser_actions", ["task_id"], unique=False)

    op.create_table(
        "browser_challenges",
        sa.Column("id", sa.String(length="36"), nullable=False),
        sa.Column("task_id", sa.String(length="36"), nullable=False),
        sa.Column("session_id", sa.String(length="128"), nullable=True),
        sa.Column("page_id", sa.String(length="64"), nullable=True),
        sa.Column("url", sa.String(length="2048"), nullable=False),
        sa.Column("kind", sa.String(length="64"), nullable=True),
        sa.Column("signals_json", sa.JSON(), nullable=True),
        sa.Column("status", sa.String(length="16"), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("resolved_at", sa.DateTime(timezone=True), nullable=True),
        sa.ForeignKeyConstraint(
            ["task_id"],
            ["tasks.id"],
            name=op.f("fk_browser_challenges_task_id_tasks"),
            ondelete="CASCADE",
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_browser_challenges")),
    )
    op.create_index(
        op.f("ix_browser_challenges_task_id"), "browser_challenges", ["task_id"], unique=False
    )


def downgrade() -> None:
    op.drop_index(op.f("ix_browser_challenges_task_id"), table_name="browser_challenges")
    op.drop_table("browser_challenges")
    op.drop_index(op.f("ix_browser_actions_task_id"), table_name="browser_actions")
    op.drop_table("browser_actions")
