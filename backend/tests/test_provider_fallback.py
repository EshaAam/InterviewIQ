"""When the AI provider is out of quota or down, interviews degrade, not fail.

A résumé is read by keyword, questions come from the built-in bank, and
finished answers wait for the provider instead of failing the interview.
"""

from __future__ import annotations

import asyncio
import uuid
from datetime import UTC, datetime, timedelta
from types import SimpleNamespace

import pytest
from httpx import AsyncClient
from sqlalchemy import func, select

from app.core.config import settings
from app.models import Evaluation, InterviewSession, LLMCall, Question, Report
from app.models.question import GroundingStatus
from app.providers import FakeProvider, LLMTransientError
from app.providers.base import LLMOverloaded, LLMRateLimited
from app.providers.canned import default_canned_responses
from app.schemas.pipeline import (
    QUESTIONS_PER_INTERVIEW,
    AnswerEvaluationResult,
    QuestionGenerationResult,
    SkillExtractionResult,
)
from app.services import pipeline, question_bank

API = settings.API_V1_PREFIX


# --- the bank itself --------------------------------------------------------


def test_skills_are_found_as_whole_words_in_order():
    found = question_bank.find_skills(
        "Built REST APIs in FastAPI on PostgreSQL; digital marketing; Docker."
    )
    assert [s.name for s in found] == ["HTTP", "FastAPI", "SQL", "Docker"]
    assert found[2].evidence_span == "PostgreSQL"  # as the résumé wrote it
    # "git" inside "digital" is not Git.
    assert "Git" not in [s.name for s in found]


def test_questions_use_the_candidates_own_skill_names_then_fill():
    picked = question_bank.pick_questions(["PostgreSQL", "Python"])
    assert len(picked) == QUESTIONS_PER_INTERVIEW
    topics = [topic for topic, _ in picked]
    # Both of each skill's questions first, labelled as the résumé names it.
    assert topics[:4] == ["PostgreSQL", "Python", "PostgreSQL", "Python"]
    assert topics[4] == "System design"
    assert len({q.text for _, q in picked}) == len(picked)  # no repeats


def test_an_unknown_skill_set_still_gets_a_full_interview():
    picked = question_bank.pick_questions(["COBOL"])
    assert len(picked) == QUESTIONS_PER_INTERVIEW
    assert all(len(q.expected_concepts) >= 3 for _, q in picked)


# --- through the API --------------------------------------------------------


async def test_a_rate_limited_resume_is_read_by_keyword(
    auth_client: AsyncClient, provider: FakeProvider
):
    provider.register(SkillExtractionResult, LLMRateLimited("429"))
    rid = (
        await auth_client.post(f"{API}/resumes", json={"text": "Python, FastAPI and React"})
    ).json()["id"]

    body = (await auth_client.get(f"{API}/resumes/{rid}")).json()
    assert body["parse_status"] == "parsed"
    assert body["failure_reason"] is None
    assert [s["name"] for s in body["skills"]] == ["Python", "FastAPI", "React"]
    assert {s["confidence"] for s in body["skills"]} == {pipeline.KEYWORD_SKILL_CONFIDENCE}


async def test_generation_falls_back_to_the_question_bank(
    auth_client: AsyncClient, provider: FakeProvider, db_session
):
    provider.register(QuestionGenerationResult, LLMRateLimited("429"))
    rid = (await auth_client.post(f"{API}/resumes", json={"text": "python sql"})).json()["id"]
    sid = (await auth_client.post(f"{API}/sessions", json={"resume_id": rid})).json()["id"]

    session = (await auth_client.get(f"{API}/sessions/{sid}")).json()
    assert session["state"] == "READY"
    assert session["total_questions"] == QUESTIONS_PER_INTERVIEW

    questions = list(
        await db_session.scalars(
            select(Question).where(Question.session_id == uuid.UUID(sid))
        )
    )
    assert {q.grounding_status for q in questions} == {GroundingStatus.QUESTION_BANK}
    assert all(q.expected_concepts for q in questions)
    row = await db_session.get(InterviewSession, uuid.UUID(sid))
    assert row.model_name == question_bank.BANK_VERSION


async def _finished_interview(client: AsyncClient) -> str:
    rid = (await client.post(f"{API}/resumes", json={"text": "python"})).json()["id"]
    sid = (await client.post(f"{API}/sessions", json={"resume_id": rid})).json()["id"]
    await client.post(f"{API}/sessions/{sid}/start")
    for i in range(QUESTIONS_PER_INTERVIEW + 1):
        resp = await client.get(f"{API}/sessions/{sid}/questions/next")
        if resp.status_code == 404:
            break
        await client.post(
            f"{API}/sessions/{sid}/answers",
            json={"question_id": resp.json()["id"], "text": "fundamentals tradeoffs"},
            headers={"Idempotency-Key": f"k{i}"},
        )
    return sid


async def test_grading_waits_for_the_provider_then_resumes(
    auth_client: AsyncClient, provider: FakeProvider, db_session
):
    sid = await _finished_interview(auth_client)
    provider.register(AnswerEvaluationResult, LLMRateLimited("daily quota"))
    await auth_client.post(f"{API}/sessions/{sid}/finish")

    session = (await auth_client.get(f"{API}/sessions/{sid}")).json()
    assert session["state"] == "EVALUATING"  # waiting, not failed
    assert "saved" in session["status_note"]
    assert "daily request limit" in session["status_note"]
    assert "daily quota" not in session["status_note"]  # no raw provider text
    assert await db_session.scalar(select(func.count()).select_from(Evaluation)) == 0

    # The quota resets; the reaper re-dispatches and grading completes.
    provider.register(
        AnswerEvaluationResult, default_canned_responses()[AnswerEvaluationResult]
    )
    await pipeline.build_report(db_session, provider, uuid.UUID(sid))
    session = (await auth_client.get(f"{API}/sessions/{sid}")).json()
    assert session["state"] in ("COMPLETED", "NEEDS_HUMAN_REVIEW")
    assert session["status_note"] is None
    assert await db_session.scalar(select(func.count()).select_from(Report)) == 1


async def test_grading_gives_up_after_the_wait_window(
    auth_client: AsyncClient, provider: FakeProvider, db_session
):
    sid = await _finished_interview(auth_client)
    provider.register(AnswerEvaluationResult, LLMOverloaded("503"))
    await auth_client.post(f"{API}/sessions/{sid}/finish")
    assert "overloaded" in (await auth_client.get(f"{API}/sessions/{sid}")).json()["status_note"]

    later = datetime.now(UTC) + timedelta(hours=settings.GRADING_WAIT_HOURS + 1)
    await pipeline.hold_for_provider(
        db_session, uuid.UUID(sid), LLMOverloaded("503"), now=later
    )
    session = (await auth_client.get(f"{API}/sessions/{sid}")).json()
    assert session["state"] == "FAILED"
    assert "Grading your answers" in session["failure_reason"]


async def test_a_rate_limited_call_is_metered_as_free(db_session, provider) -> None:
    provider.register(SkillExtractionResult, LLMRateLimited("429"))
    with pytest.raises(LLMRateLimited):
        await pipeline._complete_metered(
            db_session, provider, "skills", SkillExtractionResult,
            session_id=None, user_id=None,
        )
    await db_session.flush()
    (row,) = list(await db_session.scalars(select(LLMCall)))
    assert (row.status, row.prompt_tokens) == ("rate_limited", 0)


# --- the Celery wrapper: a quota stops retrying early ----------------------


@pytest.mark.parametrize(
    ("exc", "gives_up_at_attempt_1"),
    [
        (LLMRateLimited("429"), True),
        (LLMTransientError("reset"), False),  # may clear in seconds: keep retrying
    ],
)
def test_a_quota_falls_back_after_one_retry(monkeypatch, exc, gives_up_at_attempt_1):
    from celery.exceptions import Retry

    from app.workers import tasks

    monkeypatch.setattr(tasks, "_run", lambda op: asyncio.run(op(None, None)))

    async def failing(db, p):
        raise exc

    given_up: list[Exception] = []

    async def give_up(db, p, error):
        given_up.append(error)

    task = SimpleNamespace(
        request=SimpleNamespace(retries=settings.PROVIDER_FALLBACK_AFTER_RETRIES),
        retry=lambda exc, countdown: Retry(),
    )
    if gives_up_at_attempt_1:
        tasks._with_retries(task, failing, give_up)
        assert given_up == [exc]
    else:
        with pytest.raises(Retry):
            tasks._with_retries(task, failing, give_up)
        assert given_up == []
