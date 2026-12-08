"""The evaluation pipeline — async, idempotent, provider-agnostic.

These four functions are the actual work behind the Celery tasks. They're
written to be called directly (in tests, against a fake provider and an
in-memory DB) or wrapped by a Celery task (in production). Every function is
**idempotent**: re-running it on a session/answer already past that stage is a
no-op, so a retried worker task never double-writes.

Every provider call is metered into `LLMCall` regardless of outcome — that
ledger is what later answers "what did this interview cost?".

Error policy (the same for every stage):

- **Transient** (`LLMTransientError`, `LLMCircuitOpen`): raise. The task rolls
  back and Celery retries it later; nothing half-written survives.
- **Permanent** (anything else from the provider): record it where it
  happened — résumé `failed`, generation `FAILED`, and for grading, that one
  answer is scored on the deterministic pass alone and sent to a human.
- **Retries exhausted**: `give_up_*` marks the résumé or session failed with
  a reason, so nothing is ever left waiting forever.
"""

from __future__ import annotations

import time
import uuid
from datetime import UTC, datetime, timedelta

from sqlalchemy import delete, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import settings
from app.embedders import Embedder, get_embedder
from app.models import (
    Answer,
    Evaluation,
    ExtractedSkill,
    GroundingStatus,
    InterviewSession,
    KBChunk,
    KBCoverageMiss,
    LLMCall,
    Question,
    Report,
    Resume,
    SessionState,
)
from app.models.resume import ParseStatus
from app.providers.base import (
    LLMCircuitOpen,
    LLMError,
    LLMOverloaded,
    LLMProvider,
    LLMRateLimited,
    LLMTransientError,
)
from app.providers.cache import served_from_cache
from app.providers.gemini import answered_by
from app.schemas.pipeline import (
    QUESTIONS_PER_INTERVIEW,
    AnswerEvaluationResult,
    QuestionGenerationResult,
    SkillExtractionResult,
)
from app.services import job_match, ledger, question_bank
from app.services.citations import snapshot_chunks
from app.services.grading import grade
from app.services.grounding import GroundedContext, build_context
from app.services.grounding import build_prompt as build_grounded_prompt
from app.services.prompt_safety import UNTRUSTED_DATA_RULE, fence
from app.services.scoring import GAP_THRESHOLD, STRENGTH_THRESHOLD
from app.services.session_service import SessionService, can_transition

PROMPT_VERSION = "p6-fenced-v1"

# Worth trying again later; everything else is a real answer.
RETRYABLE: tuple[type[Exception], ...] = (LLMTransientError, LLMCircuitOpen)


def is_retryable(exc: BaseException) -> bool:
    return isinstance(exc, RETRYABLE)


# --- helpers ---

async def _meter(
    db: AsyncSession,
    provider: LLMProvider,
    *,
    session_id: uuid.UUID | None,
    user_id: uuid.UUID | None,
    prompt_tokens: int,
    completion_tokens: int,
    started: float,
    status: str,
) -> None:
    """Write one LLMCall ledger row — the audit/cost record, written on any outcome."""
    cost = (
        prompt_tokens / 1000 * settings.LLM_PRICE_PROMPT_PER_1K
        + completion_tokens / 1000 * settings.LLM_PRICE_COMPLETION_PER_1K
    )
    await ledger.record(
        db,
        LLMCall(
            session_id=session_id,
            user_id=user_id,
            provider=provider.name,
            # The model that actually answered — a fallback when the configured
            # one was overloaded — since that is the one that was billed.
            model=answered_by.get() or getattr(provider, "model", provider.name),
            prompt_tokens=prompt_tokens,
            completion_tokens=completion_tokens,
            cost_estimate=round(cost, 8),
            latency_ms=int((time.perf_counter() - started) * 1000),
            status=status,
        ),
    )


def _estimate_tokens(text: str) -> int:
    return max(1, len(text) // 4)


async def _complete_metered(
    db: AsyncSession,
    provider: LLMProvider,
    prompt: str,
    schema,
    *,
    session_id: uuid.UUID | None,
    user_id: uuid.UUID | None,
    temperature: float = 0.0,
    models_used: list[str] | None = None,
):
    """provider.complete + a ledger row for every outcome.

    `models_used`, when given, collects the model that answered — a fallback
    when the configured one was overloaded — so the caller can store the model
    that actually wrote its questions or grade, not the one it asked for.

    What a row charges depends on what actually happened:
    ok → estimated tokens; error → the prompt (it was sent); circuit open →
    nothing (no request left the building); cache hit → nothing.
    """
    started = time.perf_counter()
    prompt_tokens = _estimate_tokens(prompt)
    meter = {"session_id": session_id, "user_id": user_id, "started": started}

    token = served_from_cache.set(False)
    model_token = answered_by.set("")
    try:
        try:
            result = await provider.complete(prompt, schema, temperature=temperature)
        except LLMCircuitOpen:
            await _meter(
                db, provider, prompt_tokens=0, completion_tokens=0, status="circuit_open",
                **meter,
            )
            raise
        except LLMRateLimited:
            # Refused before any tokens were processed, so it costs nothing.
            # Charging the prompt here would also eat the candidate's daily
            # budget while their answers wait out a quota.
            await _meter(
                db, provider, prompt_tokens=0, completion_tokens=0, status="rate_limited",
                **meter,
            )
            raise
        except LLMError:
            await _meter(
                db, provider, prompt_tokens=prompt_tokens, completion_tokens=0,
                status="error", **meter,
            )
            raise

        if models_used is not None:
            models_used.append(answered_by.get() or provider.name)
        if served_from_cache.get():
            await _meter(
                db, provider, prompt_tokens=0, completion_tokens=0, status="cached", **meter
            )
        else:
            await _meter(
                db,
                provider,
                prompt_tokens=prompt_tokens,
                completion_tokens=_estimate_tokens(result.model_dump_json()),
                status="ok",
                **meter,
            )
        return result
    finally:
        served_from_cache.reset(token)
        answered_by.reset(model_token)


# --- stage 1: parse resume -> skills ---

async def parse_resume(
    db: AsyncSession, provider: LLMProvider, resume_id: uuid.UUID
) -> Resume:
    resume = await db.get(Resume, resume_id)
    if resume is None:
        raise ValueError(f"resume {resume_id} not found")
    if resume.parse_status == ParseStatus.parsed:
        return resume  # idempotent

    resume.parse_status = ParseStatus.parsing
    await db.flush()

    prompt = (
        f"{UNTRUSTED_DATA_RULE}\n\n"
        "Extract the candidate's technical skills from the resume below. For each, "
        "give a confidence and the exact words from the resume that evidence it.\n\n"
        f"{fence('resume', resume.text_content or '')}"
    )
    try:
        result: SkillExtractionResult = await _complete_metered(
            db, provider, prompt, SkillExtractionResult,
            session_id=None, user_id=resume.user_id,
        )
    except LLMError as exc:
        if is_retryable(exc):
            raise  # the task retries; the rollback returns the row to `pending`
        # Permanent: record it. `failed` is a real answer the client can show.
        resume.parse_status = ParseStatus.failed
        await db.flush()
        return resume

    # Replace any prior skills so a re-parse is clean.
    await db.execute(
        delete(ExtractedSkill).where(ExtractedSkill.resume_id == resume_id)
    )
    for skill in result.skills:
        db.add(
            ExtractedSkill(
                resume_id=resume_id,
                name=skill.name,
                confidence=skill.confidence,
                evidence_span=skill.evidence_span,
            )
        )
    resume.parse_status = ParseStatus.parsed
    resume.failure_reason = None  # a retry succeeded; clear the old reason
    await db.flush()
    return resume


# --- stage 2: generate questions ---

async def generate_questions(
    db: AsyncSession,
    provider: LLMProvider,
    session_id: uuid.UUID,
    *,
    embedder: Embedder | None = None,
) -> InterviewSession:
    session = await db.get(InterviewSession, session_id)
    if session is None:
        raise ValueError(f"session {session_id} not found")
    # Already prepared (or further along, or failed) -> nothing to do.
    if session.state not in (
        SessionState.CREATED,
        SessionState.PARSING,
        SessionState.GENERATING_QS,
    ):
        return session

    try:
        SessionService.transition(session, SessionState.PARSING)
        await db.flush()

        resume_text = ""
        if session.resume_id is not None:
            resume = await parse_resume(db, provider, session.resume_id)
            if resume.parse_status == ParseStatus.failed:
                SessionService.transition(
                    session,
                    SessionState.FAILED,
                    reason="the resume could not be read — try uploading it again",
                )
                await db.flush()
                return session
            resume_text = resume.text_content or ""

        SessionService.transition(session, SessionState.GENERATING_QS)
        session.prompt_version = PROMPT_VERSION
        session.model_name = provider.name
        await db.flush()

        # A practice interview: its topics, and what was missed on them last
        # time, steer both retrieval and the prompt.
        focus = session.focus_topics or []
        missed = await missed_concepts(db, session.user_id, focus) if focus else []

        # --- Grounding: retrieve source material for the extracted skills. ---
        # An empty context (RAG off, no skills, or nothing in the corpus clears
        # the relevance floor) falls through to the original prompt. Generation
        # must never fail just because the knowledge base is incomplete.
        context = GroundedContext()
        if settings.RAG_ENABLED and session.resume_id is not None:
            active = embedder or get_embedder()
            skills = list(
                await db.scalars(
                    select(ExtractedSkill).where(
                        ExtractedSkill.resume_id == session.resume_id
                    )
                )
            )

            # A job description shifts what the interview is *for*: asking about
            # what the resume already evidences wastes the questions, because the
            # answer is on the page. Retrieve for the gaps instead. The matching
            # runs on the local embedder, so it costs no provider quota.
            if session.job_description:
                matches = await job_match.match(active, session.job_description, skills)
                session.jd_gaps = job_match.gaps(matches)
                await db.flush()

            context = await build_context(
                db, active, skills, extra_queries=[*(session.jd_gaps or []), *focus, *missed]
            )

            # Record what the corpus could not answer. The knowledge base was
            # scoped narrowly on purpose and only improves if something says
            # what to write next; guessing produces a corpus shaped like its
            # author's assumptions rather than like real candidates.
            for missed, query in context.uncovered:
                db.add(
                    KBCoverageMiss(skill=missed, query=query, session_id=session_id)
                )
            if context.uncovered:
                await db.flush()

        if context.is_empty:
            prompt = (
                f"{UNTRUSTED_DATA_RULE}\n\n"
                f"Generate exactly {QUESTIONS_PER_INTERVIEW} interview questions for "
                f"the candidate whose resume is below.\n\n{fence('resume', resume_text)}"
            )
        else:
            prompt = build_grounded_prompt(resume_text, context)
        if focus:
            prompt += focus_instruction(focus, missed)

        used: list[str] = []
        result: QuestionGenerationResult = await _complete_metered(
            db, provider, prompt, QuestionGenerationResult,
            session_id=session_id, user_id=session.user_id, models_used=used,
        )
        # Reproducibility: the model that actually wrote these questions.
        session.model_name = used[-1] if used else provider.name

        # Copied now, while the passages are exactly what the prompt contained:
        # a later re-ingest replaces chunks, and an id alone would then cite
        # nothing.
        snapshots = await snapshot_chunks(db, list(context.sources.values()))

        # Rebuild questions so a retry doesn't collide on (session, ordinal).
        await db.execute(delete(Question).where(Question.session_id == session_id))
        for ordinal, q in enumerate(result.questions):
            # Raises LLMValidationError on an invented label, which routes
            # through the repair attempt and then the dead-letter path below.
            cited = context.chunk_ids_for(q.source_chunk_ids) if not context.is_empty else []
            db.add(
                Question(
                    session_id=session_id,
                    ordinal=ordinal,
                    text=q.text,
                    difficulty=q.difficulty,
                    topic=q.topic,
                    expected_concepts=q.expected_concepts,
                    reference_answer=q.reference_answer,
                    prompt_version=PROMPT_VERSION,
                    source_chunk_ids=cited,
                    grounded=bool(cited),
                    grounding_status=context.status_for(
                        cited, rag_enabled=settings.RAG_ENABLED
                    ),
                    source_snapshots=[snapshots[c] for c in cited if c in snapshots],
                )
            )

        SessionService.transition(session, SessionState.READY)
        await db.flush()
        return session
    except LLMError as exc:
        if is_retryable(exc):
            raise  # rolled back to CREATED; the task retries later
        # Permanent (e.g. output still malformed after the repair attempt):
        # a dead-letter. Record FAILED rather than leave the session stuck.
        SessionService.transition(
            session, SessionState.FAILED, reason=f"question generation failed: {exc}"
        )
        await db.flush()
        return session


#: A concept scored below this last time is one to practise.
MISSED_BELOW = 0.5
MAX_MISSED_CONCEPTS = 8


async def missed_concepts(
    db: AsyncSession, user_id: uuid.UUID, topics: list[str]
) -> list[str]:
    """Concepts the user missed the last time each topic was asked, newest
    first. Read from stored grades, so it costs no model call."""
    wanted = {t.strip().lower() for t in topics}
    rows = await db.execute(
        select(Question.topic, Evaluation.concept_coverage)
        .join(Answer, Answer.question_id == Question.id)
        .join(Evaluation, Evaluation.answer_id == Answer.id)
        .join(InterviewSession, Question.session_id == InterviewSession.id)
        .where(InterviewSession.user_id == user_id)
        .order_by(Evaluation.created_at.desc())
    )
    seen_topics: set[str] = set()
    missed: list[str] = []
    for topic, coverage in rows.all():
        key = topic.strip().lower()
        if key not in wanted or key in seen_topics:
            continue
        seen_topics.add(key)  # only the latest answer per topic
        missed += [c for c, v in (coverage or {}).items() if v < MISSED_BELOW]
    return list(dict.fromkeys(missed))[:MAX_MISSED_CONCEPTS]


def focus_instruction(topics: list[str], missed: list[str]) -> str:
    text = (
        "\n\nThis is a practice interview. Write every question on these topics "
        f"only: {', '.join(topics)}."
    )
    if missed:
        text += (
            " Last time the candidate missed these concepts; make sure the questions "
            f"test them: {'; '.join(missed)}."
        )
    return text


# --- stage 3: evaluate one answer ---

async def _cited_sources(db: AsyncSession, question: Question) -> list[str]:
    """The passages this question was generated from, in citation order.

    Read from the copy saved with the question, never retrieved afresh. Grading
    that retrieves would let a knowledge-base edit move the score of an
    interview that already finished, and grading that looks the ids up would
    lose the reference entirely once a re-ingest replaced those chunks. Either
    way the system would stop being able to defend a number it had already
    given someone.

    Questions from before the copy existed fall back to the live chunks. One
    that has since been removed is skipped rather than failing the grade:
    losing a source should degrade the reference, not the candidate's result.
    """
    snapshots = question.source_snapshots or []
    if snapshots:
        return [
            f"{snap.get('heading_path', '')}\n{snap['text']}"
            for snap in snapshots
            if snap.get("text")
        ]

    cited = question.source_chunk_ids or []
    if not cited:
        return []
    try:
        ids = [uuid.UUID(c) for c in cited]
    except ValueError:  # pragma: no cover - guarded at write time
        return []

    rows = list(await db.scalars(select(KBChunk).where(KBChunk.id.in_(ids))))
    by_id = {str(chunk.id): chunk for chunk in rows}
    return [
        f"{by_id[c].heading_path}\n{by_id[c].text}" for c in cited if c in by_id
    ]


async def evaluate_answer(
    db: AsyncSession,
    provider: LLMProvider,
    answer_id: uuid.UUID,
    *,
    embedder: Embedder | None = None,
) -> Evaluation:
    """Load the answer, grade it, persist the outcome.

    The grading *policy* — both passes, the reconcile, the re-run on divergence
    — lives in `app.services.grading` so the offline evaluation harness can run
    it without a database. This function is the database half: fetch rows, meter
    the calls, write one `Evaluation`.
    """
    existing = await db.scalar(
        select(Evaluation).where(Evaluation.answer_id == answer_id)
    )
    if existing is not None:
        return existing  # idempotent

    answer = await db.get(Answer, answer_id)
    if answer is None:
        raise ValueError(f"answer {answer_id} not found")
    question = await db.get(Question, answer.question_id)
    if question is None:
        raise ValueError(f"question for answer {answer_id} not found")
    session = await db.get(InterviewSession, question.session_id)

    used: list[str] = []

    async def complete(prompt: str, temperature: float) -> AnswerEvaluationResult:
        return await _complete_metered(
            db,
            provider,
            prompt,
            AnswerEvaluationResult,
            session_id=question.session_id,
            user_id=session.user_id if session else None,
            temperature=temperature,
            models_used=used,
        )

    outcome = await grade(
        question=question.text,
        concepts=question.expected_concepts or [],
        answer=answer.text,
        embedder=embedder or get_embedder(),
        complete=complete,
        is_retryable=is_retryable,
        sources=await _cited_sources(db, question),
    )

    return await _insert_evaluation(
        db,
        Evaluation(
            answer_id=answer_id,
            concept_coverage=outcome.concept_coverage,
            llm_scores=outcome.rubric,
            deterministic_score=outcome.deterministic_score,
            final_score=outcome.final_score,
            confidence=outcome.confidence,
            needs_review=outcome.needs_review,
            # The temperature-0 run is the grade of record; name its model.
            model_name=used[0] if used else provider.name,
            temperature=0.0,
            prompt_version=PROMPT_VERSION,
            run_count=outcome.run_count,
            concept_evidence=outcome.evidence or None,
        ),
    )


async def _insert_evaluation(db: AsyncSession, evaluation: Evaluation) -> Evaluation:
    """Insert inside a savepoint so a concurrent evaluator racing on the same
    answer_id (unique) doesn't poison the outer transaction — we just fetch
    and return the row that won the race."""
    try:
        async with db.begin_nested():
            db.add(evaluation)
            await db.flush()
    except IntegrityError:
        winner = await db.scalar(
            select(Evaluation).where(Evaluation.answer_id == evaluation.answer_id)
        )
        if winner is None:
            raise
        return winner
    return evaluation


# --- stage 4: build report ---

def summarize(per_topic_scores: dict[str, list[float]]) -> dict:
    """The report's numbers from final scores grouped by topic.

    Mean per topic, mean of topics overall, strengths >= 0.7, gaps < 0.5.
    One function for both the first build and every rebuild after a recruiter
    override, so the two can never disagree on how a report is computed.
    """
    per_topic = {
        topic: round(sum(scores) / len(scores), 4)
        for topic, scores in per_topic_scores.items()
    }
    overall = round(sum(per_topic.values()) / len(per_topic), 4) if per_topic else 0.0
    return {
        "overall": overall,
        "per_topic": per_topic,
        "strengths": [t for t, s in per_topic.items() if s >= STRENGTH_THRESHOLD],
        "gaps": [t for t, s in per_topic.items() if s < GAP_THRESHOLD],
    }


async def build_report(
    db: AsyncSession, provider: LLMProvider, session_id: uuid.UUID
) -> Report:
    existing = await db.scalar(select(Report).where(Report.session_id == session_id))
    if existing is not None:
        return existing  # idempotent

    session = await db.get(InterviewSession, session_id)
    if session is None:
        raise ValueError(f"session {session_id} not found")

    questions = list(
        await db.scalars(
            select(Question).where(Question.session_id == session_id)
        )
    )
    per_topic_scores: dict[str, list[float]] = {}
    needs_review = False
    for question in questions:
        answers = list(
            await db.scalars(
                select(Answer).where(Answer.question_id == question.id)
            )
        )
        for answer in answers:
            evaluation = await evaluate_answer(db, provider, answer.id)
            needs_review = needs_review or evaluation.needs_review
            per_topic_scores.setdefault(question.topic, []).append(
                evaluation.final_score
            )

    session.status_note = None  # whatever it was waiting for is over
    report = Report(session_id=session_id, **summarize(per_topic_scores))
    # A redelivered task can race the original to this point (the session's
    # report is unique). Same savepoint pattern as evaluations: the loser
    # returns the winner's report instead of failing.
    try:
        async with db.begin_nested():
            db.add(report)
            await db.flush()
    except IntegrityError:
        winner = await db.scalar(select(Report).where(Report.session_id == session_id))
        if winner is None:
            raise
        return winner

    # If any answer's passes diverged, the session goes to the human-review
    # queue instead of auto-completing.
    target = (
        SessionState.NEEDS_HUMAN_REVIEW if needs_review else SessionState.COMPLETED
    )
    SessionService.transition(session, target)
    await db.flush()
    return report


# --- after human review ---

async def rebuild_report(db: AsyncSession, session_id: uuid.UUID) -> Report | None:
    """Recompute a session's report from its evaluations as they stand now.

    Called after a recruiter overrides a score. Reads stored evaluations only
    — it never grades — so build_report stays the single evaluator. Once no
    answer in the session still needs review, the session leaves
    NEEDS_HUMAN_REVIEW for COMPLETED.

    Returns None if the report hasn't been built yet: build_report will read
    the overridden score itself when it runs.
    """
    report = await db.scalar(select(Report).where(Report.session_id == session_id))
    if report is None:
        return None

    rows = await db.execute(
        select(Question.topic, Evaluation.final_score, Evaluation.needs_review)
        .join(Answer, Answer.question_id == Question.id)
        .join(Evaluation, Evaluation.answer_id == Answer.id)
        .where(Question.session_id == session_id)
    )
    per_topic_scores: dict[str, list[float]] = {}
    still_flagged = False
    for topic, final_score, needs_review in rows.all():
        per_topic_scores.setdefault(topic, []).append(final_score)
        still_flagged = still_flagged or needs_review

    for field, value in summarize(per_topic_scores).items():
        setattr(report, field, value)

    session = await db.get(InterviewSession, session_id)
    if (
        session is not None
        and session.state == SessionState.NEEDS_HUMAN_REVIEW
        and not still_flagged
    ):
        SessionService.transition(session, SessionState.COMPLETED)
    await db.flush()
    return report


# --- when retries run out ---

def describe_failure(stage: str, exc: Exception) -> str:
    """Why a stage gave up, in words the person waiting can act on.

    The distinction that matters is *retry now* versus *come back later*. A
    rate limit or an exhausted daily quota will not clear in the next minute,
    so telling someone the server is "still working on it" sends them to refresh
    a page for hours. The raw provider message is not shown: it carries model
    names, quota identifiers and sometimes key hints, none of which belong in
    front of a candidate.
    """
    if isinstance(exc, LLMRateLimited):
        return (
            f"{stage} could not run: the AI provider's request limit has been "
            f"reached. This usually clears within a few hours — your upload is "
            f"saved, so try again later."
        )
    if isinstance(exc, LLMOverloaded):
        return (
            f"{stage} could not run: the AI provider is overloaded right now. "
            f"These spikes usually pass within minutes — nothing has been lost, "
            f"try again shortly."
        )
    if isinstance(exc, LLMCircuitOpen):
        return (
            f"{stage} could not run: the AI provider is not responding right "
            f"now. Nothing has been lost — try again in a few minutes."
        )
    if isinstance(exc, LLMTransientError):
        return (
            f"{stage} did not finish after {settings.TASK_MAX_RETRIES + 1} "
            f"attempts because the AI provider kept failing. Try again shortly."
        )
    return f"{stage} could not be completed. Try again, or upload the file afresh."


async def give_up_resume(
    db: AsyncSession, resume_id: uuid.UUID, exc: Exception | None = None
) -> None:
    """Retries exhausted on a parse: read it by keyword, or say *why* not.

    The provider being unavailable is not the résumé's fault, so the skills the
    question bank knows are read straight from the text and the interview can
    go ahead. Only when none match is the résumé marked `failed`. Leaving it
    `pending` would make the UI spin forever; `failed` without a reason makes it
    spin and then shrug. The reason is what turns it into something to act on.
    """
    resume = await db.get(Resume, resume_id)
    if resume is None or resume.parse_status == ParseStatus.parsed:
        return
    if exc is not None and settings.PROVIDER_FALLBACK_ENABLED:
        found = question_bank.find_skills(resume.text_content or "")
        if found:
            await db.execute(delete(ExtractedSkill).where(ExtractedSkill.resume_id == resume_id))
            for skill in found:
                db.add(
                    ExtractedSkill(
                        resume_id=resume_id,
                        name=skill.name,
                        # Lower than a model's: a keyword proves the word is on
                        # the page, not how well the résumé supports it.
                        confidence=KEYWORD_SKILL_CONFIDENCE,
                        evidence_span=skill.evidence_span,
                    )
                )
            resume.parse_status = ParseStatus.parsed
            resume.failure_reason = None
            await db.flush()
            return
    resume.parse_status = ParseStatus.failed
    resume.failure_reason = describe_failure("Reading your resume", exc) if exc else None
    await db.flush()


#: Confidence given to a skill found by keyword rather than by the model.
KEYWORD_SKILL_CONFIDENCE = 0.5


async def give_up_generation(
    db: AsyncSession, session_id: uuid.UUID, exc: Exception
) -> None:
    """Retries exhausted writing questions: use the question bank instead.

    The interview goes ahead on hand-written questions for the skills the
    résumé names, each marked as from the bank. With the fallback switched off
    this is `give_up_session`, as before.
    """
    if not settings.PROVIDER_FALLBACK_ENABLED:
        await give_up_session(
            db, session_id, describe_failure("Generating your questions", exc)
        )
        return

    session = await db.get(InterviewSession, session_id)
    if session is None or session.state not in (
        SessionState.CREATED,
        SessionState.PARSING,
        SessionState.GENERATING_QS,
    ):
        return  # another delivery got there first

    skill_names: list[str] = []
    if session.resume_id is not None:
        resume = await db.get(Resume, session.resume_id)
        skills = list(
            await db.scalars(
                select(ExtractedSkill)
                .where(ExtractedSkill.resume_id == session.resume_id)
                .order_by(ExtractedSkill.confidence.desc())
            )
        )
        skill_names = [s.name for s in skills]
        if resume is not None:
            skill_names += [s.name for s in question_bank.find_skills(resume.text_content or "")]
    # A practice interview's topics come first of all.
    skill_names = [*(session.focus_topics or []), *skill_names]
    # A job description says what the interview is for; its skills go first.
    if session.job_description:
        skill_names = [
            s.name for s in question_bank.find_skills(session.job_description)
        ] + skill_names

    await db.execute(delete(Question).where(Question.session_id == session_id))
    for ordinal, (topic, q) in enumerate(question_bank.pick_questions(skill_names)):
        db.add(
            Question(
                session_id=session_id,
                ordinal=ordinal,
                text=q.text,
                difficulty=q.difficulty,
                topic=topic,
                expected_concepts=list(q.expected_concepts),
                reference_answer=q.reference_answer,
                prompt_version=question_bank.BANK_VERSION,
                grounded=False,
                grounding_status=GroundingStatus.QUESTION_BANK,
            )
        )

    # Walk the FSM the way a generation would; each step is a legal edge.
    for step in (SessionState.PARSING, SessionState.GENERATING_QS, SessionState.READY):
        if session.state != step and can_transition(session.state, step):
            SessionService.transition(session, step)
    session.prompt_version = question_bank.BANK_VERSION
    session.model_name = question_bank.BANK_VERSION
    await db.flush()


async def hold_for_provider(
    db: AsyncSession,
    session_id: uuid.UUID,
    exc: Exception,
    *,
    now: datetime | None = None,
) -> None:
    """Retries exhausted grading: keep the answers waiting, don't fail them.

    The answers are saved and nothing is wrong with them; the provider is out
    of quota or down. The session stays EVALUATING with a note saying so, and
    the reaper re-dispatches grading every REAPER_EVALUATING_AFTER_MINUTES
    until it succeeds. Only after GRADING_WAIT_HOURS — longer than a daily
    quota takes to reset — is the session failed.
    """
    session = await db.get(InterviewSession, session_id)
    if session is None or session.state != SessionState.EVALUATING:
        return
    now = now or datetime.now(UTC)
    started = session.created_at
    if started is not None and started.tzinfo is None:
        started = started.replace(tzinfo=UTC)  # SQLite hands back naive datetimes
    waited_too_long = started is None or now - started > timedelta(
        hours=settings.GRADING_WAIT_HOURS
    )
    if not settings.PROVIDER_FALLBACK_ENABLED or waited_too_long:
        await give_up_session(db, session_id, describe_failure("Grading your answers", exc))
        return
    session.status_note = describe_wait(exc)
    await db.flush()


def describe_wait(exc: Exception) -> str:
    """What the candidate reads while grading waits on the provider."""
    if isinstance(exc, LLMRateLimited):
        why = "the AI provider's daily request limit has been reached"
    elif isinstance(exc, LLMOverloaded):
        why = "the AI provider is overloaded right now"
    else:
        why = "the AI provider is not responding right now"
    return (
        f"Your answers are saved. Grading is paused because {why}; it resumes "
        f"automatically, usually within a few hours. You can close this page."
    )


async def give_up_session(db: AsyncSession, session_id: uuid.UUID, reason: str) -> None:
    """Retries exhausted on generation or grading: FAILED, with the reason.

    A no-op if the session already moved on (another delivery finished it).
    """
    session = await db.get(InterviewSession, session_id)
    if session is not None and can_transition(session.state, SessionState.FAILED):
        SessionService.transition(session, SessionState.FAILED, reason=reason)
        await db.flush()


# --- the reaper ---

async def claim_stale_sessions(
    db: AsyncSession, *, now: datetime | None = None
) -> tuple[list[uuid.UUID], list[uuid.UUID]]:
    """Sessions whose job seems to have been lost: still CREATED (no one
    generated questions) or still EVALUATING (no one built the report) well
    past the time that takes. Returns (to_generate, to_report).

    "Claim" because it bumps `updated_at` on what it returns: the next sweep
    then leaves them alone for another full window, so a session that is
    merely slow gets one re-dispatch per window, not one every five minutes.
    Re-dispatching is safe either way — every stage is idempotent.
    """
    now = now or datetime.now(UTC)
    created_cutoff = now - timedelta(minutes=settings.REAPER_CREATED_AFTER_MINUTES)
    evaluating_cutoff = now - timedelta(minutes=settings.REAPER_EVALUATING_AFTER_MINUTES)

    stale = list(
        await db.scalars(
            select(InterviewSession).where(
                (
                    (InterviewSession.state == SessionState.CREATED)
                    & (InterviewSession.updated_at < created_cutoff)
                )
                | (
                    (InterviewSession.state == SessionState.EVALUATING)
                    & (InterviewSession.updated_at < evaluating_cutoff)
                )
            )
        )
    )
    for session in stale:
        session.updated_at = now
    await db.flush()
    return (
        [s.id for s in stale if s.state == SessionState.CREATED],
        [s.id for s in stale if s.state == SessionState.EVALUATING],
    )
