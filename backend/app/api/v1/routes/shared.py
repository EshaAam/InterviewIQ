"""Public, unauthenticated report links.

A candidate shares a completed report with `POST /sessions/{id}/share` and
can revoke it at any time. The page shows scores only: no answers, no email,
no integrity signals. The token is 128 random bits, so links cannot be guessed
or enumerated.
"""

from __future__ import annotations

from fastapi import APIRouter, HTTPException, status
from sqlalchemy import func, select

from app.api.deps import DbSession
from app.models import InterviewSession, Question, Report, SessionState
from app.schemas.interview import SharedReportRead
from app.services.reports import was_human_reviewed

router = APIRouter(prefix="/shared", tags=["shared"])


@router.get("/{token}", response_model=SharedReportRead)
async def shared_report(token: str, db: DbSession) -> SharedReportRead:
    row = (
        await db.execute(
            select(Report, InterviewSession)
            .join(InterviewSession, Report.session_id == InterviewSession.id)
            .where(Report.share_token == token)
        )
    ).one_or_none()
    # Revoked, never existed, or (defensively) no longer a finished report.
    if row is None or row[1].state != SessionState.COMPLETED:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "This link is not available")
    report, session = row
    questions = await db.scalar(
        select(func.count(Question.id)).where(Question.session_id == session.id)
    )
    return SharedReportRead(
        overall=report.overall,
        per_topic=report.per_topic,
        strengths=report.strengths,
        gaps=report.gaps,
        human_reviewed=await was_human_reviewed(db, session.id),
        questions=questions or 0,
        completed_at=session.updated_at,
    )
