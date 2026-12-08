"""Report sharing, practice focus, and a grading audit trail

- `reports.share_token` / `shared_at`: a revocable public link to a report.
- `interview_sessions.focus_topics`: a practice interview's chosen topics.
- `evaluations.original_final_score`: the score before a recruiter overrode
  it, so overrides can be measured against what the graders said.
- `evaluations.concept_evidence`: the answer sentence the rule-based pass
  matched to each expected concept.

Revision ID: c1d4e7a2b9f0
Revises: a7c2e4f9b1d3
Create Date: 2026-11-23
"""

from __future__ import annotations

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "c1d4e7a2b9f0"
down_revision: str | None = "a7c2e4f9b1d3"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.add_column("reports", sa.Column("share_token", sa.String(length=64), nullable=True))
    op.add_column(
        "reports", sa.Column("shared_at", sa.DateTime(timezone=True), nullable=True)
    )
    op.create_index("ix_reports_share_token", "reports", ["share_token"], unique=True)
    op.add_column("interview_sessions", sa.Column("focus_topics", sa.JSON(), nullable=True))
    op.add_column(
        "evaluations", sa.Column("original_final_score", sa.Float(), nullable=True)
    )
    op.add_column("evaluations", sa.Column("concept_evidence", sa.JSON(), nullable=True))


def downgrade() -> None:
    op.drop_column("evaluations", "concept_evidence")
    op.drop_column("evaluations", "original_final_score")
    op.drop_column("interview_sessions", "focus_topics")
    op.drop_index("ix_reports_share_token", table_name="reports")
    op.drop_column("reports", "shared_at")
    op.drop_column("reports", "share_token")
