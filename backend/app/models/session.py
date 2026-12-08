"""InterviewSession — the domain spine.

The `state` column is driven exclusively through `SessionService.transition`
(see app/services/session_service.py). Nothing else should write to it.
"""

from __future__ import annotations

import enum
import uuid
from datetime import datetime

from sqlalchemy import JSON, DateTime, ForeignKey, String, Text
from sqlalchemy import Enum as SAEnum
from sqlalchemy.orm import Mapped, mapped_column

from app.db.base import Base, TimestampMixin, UUIDPrimaryKeyMixin


class SessionState(enum.StrEnum):
    CREATED = "CREATED"
    PARSING = "PARSING"
    GENERATING_QS = "GENERATING_QS"
    READY = "READY"
    IN_PROGRESS = "IN_PROGRESS"
    EVALUATING = "EVALUATING"
    COMPLETED = "COMPLETED"
    NEEDS_HUMAN_REVIEW = "NEEDS_HUMAN_REVIEW"
    FAILED = "FAILED"
    EXPIRED = "EXPIRED"


class InterviewSession(UUIDPrimaryKeyMixin, TimestampMixin, Base):
    __tablename__ = "interview_sessions"

    user_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("users.id", ondelete="CASCADE"), index=True
    )
    resume_id: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("resumes.id", ondelete="SET NULL"), default=None
    )
    state: Mapped[SessionState] = mapped_column(
        SAEnum(SessionState, name="session_state"),
        default=SessionState.CREATED,
        index=True,
    )
    # Set when a terminal-failure state is entered; nulled on recovery.
    failure_reason: Mapped[str | None] = mapped_column(String(500), default=None)
    # Why a session is waiting, when its state alone would mislead: answers
    # held for the AI provider's quota to reset are EVALUATING for hours.
    # Cleared when the wait ends.
    status_note: Mapped[str | None] = mapped_column(String(500), default=None)
    # A practice interview's topics: questions are written on these only.
    focus_topics: Mapped[list[str] | None] = mapped_column(JSON, default=None)
    # Server-authoritative deadline. The client is never trusted with time.
    expires_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), default=None
    )

    # Reproducibility metadata (populated in later phases).
    #: Optional job description this interview is for. When present, question
    #: generation targets the requirements the resume does not evidence rather
    #: than the skills it does - the gap is what an interview should probe.
    job_description: Mapped[str | None] = mapped_column(Text, nullable=True)
    #: Requirements found in the JD but not evidenced by the resume, written
    #: at generation time. Stored rather than recomputed so a recruiter sees
    #: what the questions actually targeted, not what they would target now.
    jd_gaps: Mapped[list[str]] = mapped_column(JSON, default=list)
    prompt_version: Mapped[str | None] = mapped_column(String(64), default=None)
    model_name: Mapped[str | None] = mapped_column(String(128), default=None)
