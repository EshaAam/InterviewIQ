"""Recruiter routes — the human-review queue (design spec §7).

Recruiter-only (role-gated). Recruiters browse sessions, pull the queue of
answers whose two scoring passes diverged (`needs_review`), and override a
score — which is recorded with the reviewer's id and note for audit.
"""

from __future__ import annotations

import uuid
from typing import Annotated

from fastapi import APIRouter, Depends, HTTPException, Query, Response, status
from sqlalchemy import func, select

from app.api.deps import CurrentUser, DbSession, require_role
from app.core.config import settings
from app.core.demo import DEMO_CANDIDATE_EMAILS, is_demo_email
from app.models import (
    Answer,
    Evaluation,
    InterviewSession,
    LLMCall,
    Question,
    Report,
    Resume,
    User,
)
from app.models.session import SessionState
from app.models.user import UserRole
from app.schemas.interview import (
    AnswerDetail,
    CalibrationOverride,
    CalibrationRead,
    CalibrationTopic,
    CitedSourceRead,
    CostSummary,
    EvaluationDetail,
    EvaluationReviewPage,
    EvaluationReviewRead,
    IntegritySignalRead,
    LLMCallRead,
    OverrideRequest,
    OverrideResult,
    QuestionDetail,
    RecruiterSessionDetail,
    RecruiterSessionRead,
    SkillMapRead,
)
from app.services.budget import utc_day_start
from app.services.citations import load_citations
from app.services.integrity import assess, assess_resume, flagged_sessions
from app.services.pipeline import rebuild_report
from app.services.reports import pdf_response, render_session_pdf, to_report_read
from app.services.skill_map import build_skill_map

router = APIRouter(
    prefix="/recruiter",
    tags=["recruiter"],
    dependencies=[Depends(require_role(UserRole.recruiter))],
)


def _hidden_from(viewer: User, candidate_email: str) -> bool:
    """A demo recruiter is shared by every visitor to the public site, so it
    sees only the demo candidates, never a real person's interviews."""
    return is_demo_email(viewer.email) and candidate_email not in DEMO_CANDIDATE_EMAILS


def _scoped(query, viewer: User):  # noqa: ANN001, ANN202 - any Select joined to User
    if is_demo_email(viewer.email):
        return query.where(User.email.in_(DEMO_CANDIDATE_EMAILS))
    return query


@router.get("/sessions", response_model=list[RecruiterSessionRead])
async def list_sessions(
    db: DbSession,
    viewer: CurrentUser,
    state: SessionState | None = None,
    limit: Annotated[int, Query(ge=1, le=100)] = 20,
    offset: Annotated[int, Query(ge=0)] = 0,
) -> list[RecruiterSessionRead]:
    query = (
        select(InterviewSession, User.email)
        .join(User, InterviewSession.user_id == User.id)
        .order_by(InterviewSession.created_at.desc())
    )
    if state is not None:
        query = query.where(InterviewSession.state == state)
    query = _scoped(query, viewer)
    rows = (await db.execute(query.limit(limit).offset(offset))).all()
    flagged = await flagged_sessions(db, (s.id for s, _ in rows))
    return [
        RecruiterSessionRead(
            id=s.id,
            user_id=s.user_id,
            candidate_email=email,
            state=s.state,
            created_at=s.created_at,
            integrity_flag=s.id in flagged,
        )
        for s, email in rows
    ]


@router.get("/sessions/{session_id}", response_model=RecruiterSessionDetail)
async def session_detail(
    session_id: uuid.UUID, db: DbSession, viewer: CurrentUser
) -> RecruiterSessionDetail:
    """One interview end to end: candidate, every question with its answers
    and their grades, and the report if there is one."""
    row = (
        await db.execute(
            select(InterviewSession, User.email)
            .join(User, InterviewSession.user_id == User.id)
            .where(InterviewSession.id == session_id)
        )
    ).one_or_none()
    if row is None or _hidden_from(viewer, row[1]):
        raise HTTPException(status.HTTP_404_NOT_FOUND, "Session not found")
    session, email = row

    questions = list(
        await db.scalars(
            select(Question)
            .where(Question.session_id == session_id)
            .order_by(Question.ordinal)
        )
    )
    # Answers joined to their (optional) evaluation, for all questions at once.
    answer_rows = (
        await db.execute(
            select(Answer, Evaluation)
            .join(Question, Answer.question_id == Question.id)
            .outerjoin(Evaluation, Evaluation.answer_id == Answer.id)
            .where(Question.session_id == session_id)
            .order_by(Answer.submitted_at)
        )
    ).all()
    answers_by_question: dict[uuid.UUID, list[AnswerDetail]] = {}
    integrity_flag = False
    for answer, evaluation in answer_rows:
        detail = AnswerDetail.model_validate(answer)
        if evaluation is not None:
            detail.evaluation = EvaluationDetail.model_validate(evaluation)
        detail.integrity = [IntegritySignalRead.model_validate(s) for s in assess(answer)]
        integrity_flag = integrity_flag or bool(detail.integrity)
        answers_by_question.setdefault(answer.question_id, []).append(detail)

    resume = await db.get(Resume, session.resume_id) if session.resume_id else None
    resume_integrity = [
        IntegritySignalRead.model_validate(signal) for signal in assess_resume(resume)
    ]
    integrity_flag = integrity_flag or bool(resume_integrity)

    citations = await load_citations(db, questions)
    report = await db.scalar(select(Report).where(Report.session_id == session_id))
    return RecruiterSessionDetail(
        id=session.id,
        user_id=session.user_id,
        candidate_email=email,
        state=session.state,
        created_at=session.created_at,
        expires_at=session.expires_at,
        failure_reason=session.failure_reason,
        job_description=session.job_description,
        jd_gaps=session.jd_gaps or [],
        resume_integrity=resume_integrity,
        questions=[
            QuestionDetail(
                id=q.id,
                ordinal=q.ordinal,
                topic=q.topic,
                difficulty=q.difficulty,
                text=q.text,
                expected_concepts=q.expected_concepts or [],
                grounded=q.grounded,
                grounding_status=q.grounding_status,
                sources=[
                    CitedSourceRead.model_validate(c) for c in citations.get(q.id, [])
                ],
                answers=answers_by_question.get(q.id, []),
            )
            for q in questions
        ],
        report=await to_report_read(db, report) if report is not None else None,
        integrity_flag=integrity_flag,
    )


@router.get(
    "/sessions/{session_id}/report.pdf",
    response_class=Response,
    responses={200: {"content": {"application/pdf": {}}}},
)
async def session_report_pdf(
    session_id: uuid.UUID, db: DbSession, viewer: CurrentUser
) -> Response:
    """The recruiter's copy: adds the candidate's email and integrity signals."""
    row = (
        await db.execute(
            select(InterviewSession, User.email)
            .join(User, InterviewSession.user_id == User.id)
            .where(InterviewSession.id == session_id)
        )
    ).one_or_none()
    if row is None or _hidden_from(viewer, row[1]):
        raise HTTPException(status.HTTP_404_NOT_FOUND, "Session not found")
    session, email = row
    report = await db.scalar(select(Report).where(Report.session_id == session_id))
    if report is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "Report not ready")
    pdf = await render_session_pdf(
        db, session, report, candidate_email=email, include_integrity=True
    )
    return pdf_response(pdf, session.id)


@router.get("/candidates/{user_id}/skill-map", response_model=SkillMapRead)
async def candidate_skill_map(
    user_id: uuid.UUID, db: DbSession, viewer: CurrentUser
) -> SkillMapRead:
    """One candidate across all their interviews: what they have demonstrated,
    where they are weak, and what on their résumé nobody has asked about."""
    candidate = await db.get(User, user_id)
    if candidate is None or _hidden_from(viewer, candidate.email):
        raise HTTPException(status.HTTP_404_NOT_FOUND, "Candidate not found")
    skill_map = await build_skill_map(db, user_id)
    skill_map.candidate_email = candidate.email
    return skill_map


@router.get("/evaluations", response_model=EvaluationReviewPage)
async def review_queue(
    db: DbSession,
    viewer: CurrentUser,
    needs_review: bool = True,
    limit: Annotated[int, Query(ge=1, le=100)] = 20,
    offset: Annotated[int, Query(ge=0)] = 0,
) -> EvaluationReviewPage:
    base = (
        select(Evaluation, Question, Answer, User.email)
        .join(Answer, Evaluation.answer_id == Answer.id)
        .join(Question, Answer.question_id == Question.id)
        .join(InterviewSession, Question.session_id == InterviewSession.id)
        .join(User, InterviewSession.user_id == User.id)
    )
    if needs_review:
        base = base.where(Evaluation.needs_review.is_(True))
    base = _scoped(base, viewer)

    total = await db.scalar(select(func.count()).select_from(base.subquery()))
    result = await db.execute(
        base.order_by(Evaluation.created_at.desc()).limit(limit).offset(offset)
    )
    rows = result.all()
    # One lookup for the whole page, not one per row.
    citations = await load_citations(db, [q for _, q, _, _ in rows])
    return EvaluationReviewPage(
        total=total or 0,
        items=[
            EvaluationReviewRead(
                id=ev.id,
                answer_id=ev.answer_id,
                session_id=q.session_id,
                candidate_email=email,
                topic=q.topic,
                question_text=q.text,
                answer_text=a.text,
                final_score=ev.final_score,
                deterministic_score=ev.deterministic_score,
                confidence=ev.confidence,
                needs_review=ev.needs_review,
                run_count=ev.run_count,
                grounded=q.grounded,
                grounding_status=q.grounding_status,
                sources=[
                    CitedSourceRead.model_validate(c) for c in citations.get(q.id, [])
                ],
                expected_concepts=q.expected_concepts or [],
                concept_evidence=ev.concept_evidence or {},
            )
            for ev, q, a, email in rows
        ],
    )


@router.post("/evaluations/{evaluation_id}/override", response_model=OverrideResult)
async def override_evaluation(
    evaluation_id: uuid.UUID,
    payload: OverrideRequest,
    db: DbSession,
    recruiter: CurrentUser,
) -> OverrideResult:
    evaluation = await db.get(Evaluation, evaluation_id)
    if evaluation is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "Evaluation not found")

    if evaluation.original_final_score is None:
        # Kept from the first override only: what the graders said.
        evaluation.original_final_score = evaluation.final_score
    evaluation.final_score = payload.final_score
    evaluation.needs_review = False
    evaluation.overridden_by_id = recruiter.id
    evaluation.override_note = payload.note
    await db.flush()

    # The report is a rollup of final scores, so it is stale the moment one
    # changes. Rebuild it now — and let the session leave review once nothing
    # in it is still flagged.
    session_id = await db.scalar(
        select(Question.session_id)
        .join(Answer, Answer.question_id == Question.id)
        .where(Answer.id == evaluation.answer_id)
    )
    session_state = None
    if session_id is not None:
        await rebuild_report(db, session_id)
        session_state = (await db.get(InterviewSession, session_id)).state

    result = OverrideResult.model_validate(evaluation)
    result.session_state = session_state
    return result


@router.get("/costs", response_model=CostSummary)
async def costs(
    db: DbSession,
    limit: Annotated[int, Query(ge=1, le=200)] = 25,
) -> CostSummary:
    """Today's spend across *all* users, plus the tail of the ledger.

    These are organisation-wide totals. `daily_token_budget` is the
    *per-user* cap the 429 enforces (each user's own rows, summed by
    `services/budget.py`), included for scale — the org total is expected to
    exceed it once more than a handful of people have interviewed.
    """
    day_start = utc_day_start()
    totals = (
        await db.execute(
            select(
                func.coalesce(
                    func.sum(LLMCall.prompt_tokens + LLMCall.completion_tokens), 0
                ),
                func.coalesce(func.sum(LLMCall.cost_estimate), 0.0),
                func.count(LLMCall.id),
            ).where(LLMCall.created_at >= day_start)
        )
    ).one()
    failed = await db.scalar(
        select(func.count(LLMCall.id)).where(
            LLMCall.created_at >= day_start, LLMCall.status != "ok"
        )
    )
    recent = await db.scalars(
        select(LLMCall).order_by(LLMCall.created_at.desc()).limit(limit)
    )
    return CostSummary(
        tokens_today=int(totals[0] or 0),
        spend_today=float(totals[1] or 0.0),
        calls_today=int(totals[2] or 0),
        failed_today=int(failed or 0),
        daily_token_budget=settings.USER_DAILY_TOKEN_BUDGET,
        recent=[LLMCallRead.model_validate(row) for row in recent],
    )


@router.get("/calibration", response_model=CalibrationRead)
async def calibration(db: DbSession, viewer: CurrentUser) -> CalibrationRead:
    """How far people move the graders, measured from recorded overrides.

    Each override is a human label on a real answer. Its distance from the
    reconciled score, from the rule-based pass and from the model's coverage is
    the grader's error as people see it; per topic, it shows where the graders
    drift. `cli export-overrides` turns the same rows into golden-set candidates.
    """
    base = (
        select(Evaluation, Question.topic, Question.session_id)
        .join(Answer, Evaluation.answer_id == Answer.id)
        .join(Question, Answer.question_id == Question.id)
        .join(InterviewSession, Question.session_id == InterviewSession.id)
        .join(User, InterviewSession.user_id == User.id)
    )
    base = _scoped(base, viewer)
    graded = await db.scalar(select(func.count()).select_from(base.subquery()))
    rows = (
        await db.execute(
            base.where(Evaluation.overridden_by_id.is_not(None)).order_by(
                Evaluation.updated_at.desc()
            )
        )
    ).all()

    def mean(values: list[float]) -> float | None:
        return round(sum(values) / len(values), 4) if values else None

    overrides: list[CalibrationOverride] = []
    shifts: dict[str, list[float]] = {}
    for ev, topic, session_id in rows:
        coverage = list((ev.concept_coverage or {}).values())
        model = sum(coverage) / len(coverage) if coverage else None
        overrides.append(
            CalibrationOverride(
                evaluation_id=ev.id,
                session_id=session_id,
                topic=topic,
                original=ev.original_final_score,
                human=ev.final_score,
                rule_based=ev.deterministic_score,
                model=round(model, 4) if model is not None else None,
                note=ev.override_note,
                at=ev.updated_at,
            )
        )
        if ev.original_final_score is not None:
            shifts.setdefault(topic, []).append(ev.final_score - ev.original_final_score)

    return CalibrationRead(
        graded=graded or 0,
        overridden=len(overrides),
        mean_abs_vs_original=mean(
            [abs(o.human - o.original) for o in overrides if o.original is not None]
        ),
        mean_abs_vs_rule_based=mean([abs(o.human - o.rule_based) for o in overrides]),
        mean_abs_vs_model=mean(
            [abs(o.human - o.model) for o in overrides if o.model is not None]
        ),
        by_topic=sorted(
            (
                CalibrationTopic(topic=t, overrides=len(v), mean_shift=round(sum(v) / len(v), 4))
                for t, v in shifts.items()
            ),
            key=lambda c: (-c.overrides, c.topic),
        ),
        recent=overrides[:20],
    )
