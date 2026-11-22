"""A status note on interview sessions

`status_note` explains a wait the state alone cannot, such as answers held
until the AI provider's quota resets. It is cleared when the wait ends.

Revision ID: a7c2e4f9b1d3
Revises: d4b0f6a28c53
Create Date: 2026-11-22
"""

from __future__ import annotations

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "a7c2e4f9b1d3"
down_revision: str | None = "d4b0f6a28c53"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.add_column(
        "interview_sessions",
        sa.Column("status_note", sa.String(length=500), nullable=True),
    )


def downgrade() -> None:
    op.drop_column("interview_sessions", "status_note")
