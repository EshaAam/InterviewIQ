"""Sharing, practice, highlighted evidence, calibration and deleting data."""

from __future__ import annotations

import uuid
from pathlib import Path

import pytest
from httpx import AsyncClient
from sqlalchemy import select

from app.cli import overrides_as_golden
from app.core.config import settings
from app.main import app
from app.models import Evaluation, InterviewSession, Resume, User
from app.schemas.pipeline import QUESTIONS_PER_INTERVIEW, QuestionGenerationResult
from app.services.demo import DEMO_SHARE_TOKEN, seed_demo
from app.services.grading import concept_evidence, split_sentences
from app.services.storage import LocalFileStorage, get_storage

API = settings.API_V1_PREFIX


async def _finished(client: AsyncClient, answer: str = "fundamentals tradeoffs") -> str:
    rid = (await client.post(f"{API}/resumes", json={"text": "python sql"})).json()["id"]
    sid = (await client.post(f"{API}/sessions", json={"resume_id": rid})).json()["id"]
    await client.post(f"{API}/sessions/{sid}/start")
    for i in range(QUESTIONS_PER_INTERVIEW + 1):
        resp = await client.get(f"{API}/sessions/{sid}/questions/next")
        if resp.status_code == 404:
            break
        await client.post(
            f"{API}/sessions/{sid}/answers",
            json={"question_id": resp.json()["id"], "text": answer},
            headers={"Idempotency-Key": f"k{i}"},
        )
    await client.post(f"{API}/sessions/{sid}/finish")
    return sid


# --- N4: sharing -----------------------------------------------------------


async def test_a_completed_report_can_be_shared_and_revoked(auth_client: AsyncClient):
    # A full answer, so both graders agree and the session completes.
    sid = await _finished(auth_client, "fundamentals tradeoffs in production")
    assert (await auth_client.get(f"{API}/sessions/{sid}")).json()["state"] == "COMPLETED"

    token = (await auth_client.post(f"{API}/sessions/{sid}/share")).json()["token"]
    # Idempotent: sharing again returns the same link.
    again = (await auth_client.post(f"{API}/sessions/{sid}/share")).json()["token"]
    assert again == token
    assert (await auth_client.get(f"{API}/sessions/{sid}/report")).json()["share_token"] == token

    public = await auth_client.get(f"{API}/shared/{token}", headers={"Authorization": ""})
    assert public.status_code == 200
    body = public.json()
    assert set(body) == {
        "overall", "per_topic", "strengths", "gaps", "human_reviewed", "questions",
        "completed_at",
    }  # no answers, no email
    assert body["questions"] == QUESTIONS_PER_INTERVIEW

    assert (await auth_client.delete(f"{API}/sessions/{sid}/share")).status_code == 204
    assert (await auth_client.get(f"{API}/shared/{token}")).status_code == 404


async def test_an_unfinished_report_cannot_be_shared(auth_client: AsyncClient):
    rid = (await auth_client.post(f"{API}/resumes", json={"text": "python"})).json()["id"]
    sid = (await auth_client.post(f"{API}/sessions", json={"resume_id": rid})).json()["id"]
    assert (await auth_client.post(f"{API}/sessions/{sid}/share")).status_code == 409


async def test_unknown_share_links_are_404(client: AsyncClient):
    assert (await client.get(f"{API}/shared/not-a-token")).status_code == 404


# --- N1: practice ----------------------------------------------------------


async def test_practice_targets_the_topics_and_what_was_missed(
    auth_client: AsyncClient, provider
):
    await _finished(auth_client, "nothing useful")  # every concept missed
    resp = await auth_client.post(f"{API}/sessions/practice", json={"topics": ["python"]})
    assert resp.status_code == 202
    sid = resp.json()["id"]
    assert (await auth_client.get(f"{API}/sessions/{sid}")).json()["state"] == "READY"

    prompt = [p for name, p in provider.completions if name == "QuestionGenerationResult"][-1]
    assert "practice interview" in prompt
    assert "only: python." in prompt
    assert "python fundamentals" in prompt  # a concept missed last time


async def test_practice_needs_a_resume(auth_client: AsyncClient):
    resp = await auth_client.post(f"{API}/sessions/practice", json={"topics": ["python"]})
    assert resp.status_code == 409


async def test_practice_falls_back_to_the_bank_on_its_topics(
    auth_client: AsyncClient, provider, db_session
):
    from app.providers.base import LLMRateLimited

    await auth_client.post(f"{API}/resumes", json={"text": "python"})
    provider.register(QuestionGenerationResult, LLMRateLimited("429"))
    sid = (
        await auth_client.post(f"{API}/sessions/practice", json={"topics": ["Docker"]})
    ).json()["id"]
    session = await db_session.get(InterviewSession, uuid.UUID(sid))
    assert session.focus_topics == ["Docker"]
    topics = (await auth_client.get(f"{API}/sessions/{sid}")).json()["topics"]
    assert topics[0] == "Docker"


# --- N2: where each concept was found -------------------------------------


class _Stub:
    """Each text embeds as a one-hot on the first keyword it contains."""

    KEYS = ["index", "write", "plan"]

    async def embed(self, texts):
        out = []
        for t in texts:
            vec = [0.0] * len(self.KEYS)
            for i, k in enumerate(self.KEYS):
                if k in t.lower():
                    vec[i] = 1.0
                    break
            out.append(vec)
        return out


def test_sentences_are_split_and_fragments_dropped():
    assert split_sentences("Yes. An index avoids a scan! Writes get slower.\nOK") == [
        "An index avoids a scan!",
        "Writes get slower.",
    ]


async def test_each_concept_gets_its_best_sentence_or_none():
    found = await concept_evidence(
        _Stub(),
        "An index avoids a full scan. Every write must update it too.",
        ["index lookup", "write cost", "plan with EXPLAIN"],
        threshold=0.9,
    )
    assert found == {
        "index lookup": "An index avoids a full scan.",
        "write cost": "Every write must update it too.",
    }


# --- N3: overrides become measurable ---------------------------------------


async def test_an_override_keeps_the_original_and_feeds_calibration(
    auth_client: AsyncClient, recruiter, db_session
):
    await _finished(auth_client)
    headers = await recruiter("lead@example.com")
    every = f"{API}/recruiter/evaluations?needs_review=false"
    item = (await auth_client.get(every, headers=headers)).json()["items"][0]
    await auth_client.post(
        f"{API}/recruiter/evaluations/{item['id']}/override",
        json={"final_score": 0.9, "note": "covers it in other words"},
        headers=headers,
    )
    # A second override must not lose what the graders originally said.
    await auth_client.post(
        f"{API}/recruiter/evaluations/{item['id']}/override",
        json={"final_score": 0.8, "note": "on reflection"},
        headers=headers,
    )
    ev = await db_session.get(Evaluation, uuid.UUID(item["id"]))
    await db_session.refresh(ev)
    assert ev.original_final_score == pytest.approx(item["final_score"])

    cal = (await auth_client.get(f"{API}/recruiter/calibration", headers=headers)).json()
    assert cal["overridden"] == 1
    assert cal["graded"] == QUESTIONS_PER_INTERVIEW
    assert cal["mean_abs_vs_original"] == pytest.approx(abs(0.8 - item["final_score"]), abs=1e-3)
    assert cal["by_topic"][0]["overrides"] == 1

    golden = await overrides_as_golden(db_session)
    assert len(golden) == 1
    assert (golden[0].label, golden[0].labeled_by) == (0.75, "human")  # 0.8 snapped


# --- N5: deleting data ------------------------------------------------------


@pytest.fixture
def uploads(client: AsyncClient, tmp_path: Path) -> Path:
    app.dependency_overrides[get_storage] = lambda: LocalFileStorage(tmp_path)
    return tmp_path


_CV = (
    b"Backend developer. Five years of Python, FastAPI and PostgreSQL. Built REST APIs, "
    b"background workers with Celery and Redis, and Docker-based deployments on AWS."
)


async def _upload(client: AsyncClient) -> str:
    resp = await client.post(
        f"{API}/resumes/upload",
        files={"file": ("cv.txt", _CV, "text/plain")},
    )
    assert resp.status_code == 202, resp.text
    return resp.json()["id"]


async def test_deleting_a_resume_removes_the_file(auth_client: AsyncClient, uploads: Path):
    rid = await _upload(auth_client)
    assert any(uploads.rglob("*"))
    assert (await auth_client.delete(f"{API}/resumes/{rid}")).status_code == 204
    assert not [p for p in uploads.rglob("*") if p.is_file()]
    assert (await auth_client.get(f"{API}/resumes/{rid}")).status_code == 404


async def test_deleting_the_account_needs_the_password(
    auth_client: AsyncClient, uploads: Path, db_session
):
    await _upload(auth_client)
    wrong = await auth_client.post(f"{API}/auth/delete-account", json={"password": "nope"})
    assert wrong.status_code == 403

    ok = await auth_client.post(
        f"{API}/auth/delete-account", json={"password": "hunter2secret"}
    )
    assert ok.status_code == 204
    assert await db_session.scalar(select(User).where(User.email == "cand@example.com")) is None
    assert not [p for p in uploads.rglob("*") if p.is_file()]
    login = await auth_client.post(
        f"{API}/auth/login", json={"email": "cand@example.com", "password": "hunter2secret"}
    )
    assert login.status_code == 401


# --- the demo shows all of it ----------------------------------------------


async def test_the_demo_has_a_share_link_an_override_and_highlights(
    client: AsyncClient, db_session, monkeypatch
):
    monkeypatch.setattr(settings, "DEMO_ENABLED", True)
    await seed_demo(db_session)
    await db_session.commit()

    assert (await client.get(f"{API}/shared/{DEMO_SHARE_TOKEN}")).json()["human_reviewed"]

    token = (
        await client.post(f"{API}/auth/demo", json={"role": "recruiter"})
    ).json()["access_token"]
    headers = {"Authorization": f"Bearer {token}"}
    cal = (await client.get(f"{API}/recruiter/calibration", headers=headers)).json()
    assert cal["overridden"] == 1
    queue = (await client.get(f"{API}/recruiter/evaluations", headers=headers)).json()
    assert all(item["concept_evidence"] for item in queue["items"])

    # Read-only still holds for the new writes.
    demo_candidate = (
        await client.post(f"{API}/auth/demo", json={"role": "candidate"})
    ).json()["access_token"]
    resp = await client.post(
        f"{API}/auth/delete-account",
        json={"password": "x"},
        headers={"Authorization": f"Bearer {demo_candidate}"},
    )
    assert resp.status_code == 403
    assert await db_session.scalar(select(Resume.id).limit(1)) is not None
