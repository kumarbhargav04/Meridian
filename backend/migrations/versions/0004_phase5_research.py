"""Phase 5 research metadata on visited pages: adapter, source platform, snippet.

Revision ID: 0004_phase5
Revises: 0003_phase4
Create Date: 2026-12-31
"""

from __future__ import annotations

from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op

revision: str = "0004_phase5"
down_revision: Union[str, None] = "0003_phase4"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    with op.batch_alter_table("visited_pages") as batch:
        batch.add_column(sa.Column("source_adapter", sa.String(length="32"), nullable=True))
        batch.add_column(sa.Column("source", sa.String(length="32"), nullable=True))
        batch.add_column(sa.Column("snippet", sa.Text(), nullable=True))


def downgrade() -> None:
    with op.batch_alter_table("visited_pages") as batch:
        batch.drop_column("snippet")
        batch.drop_column("source")
        batch.drop_column("source_adapter")
