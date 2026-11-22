"""The public demo: seeded, read-only, and walled off from real candidates."""

from __future__ import annotations

import uuid

import pytest
from httpx import AsyncClient
from sqlalchemy import func, select

from app.core.config import settings
from app.core.demo import DEMO_CANDIDATE_EMAIL, DEMO_RECRUITER_EMAIL, READ_ONLY_DETAIL
from app.models import Evaluation, InterviewSession, User
from app.models.session import SessionState
from app.services.demo import seed_demo

API = settings.API_V1_PREFIX


@pytest.fixture
def demo_on(monkeypatch):
    monkeypatch.setattr(settings, "DEMO_ENABLED", True)


async def _demo_headers(client: AsyncClient, role: str) -> tuple[dict[str, str], str]:
    resp = await client.post(f"{API}/auth/demo", json={"role": role})
    assert resp.status_code == 200, resp.text
    body = resp.json()
    return {"Authorization": f"Bearer {body['access_token']}"}, body["next"]


async def test_seeding_is_idempotent_and_goes_through_the_real_rules(db_session):
    assert await seed_demo(db_session) is True
    assert await seed_demo(db_session) is False

    sessions = list(await db_session.scalars(select(InterviewSession)))
    assert sorted(s.state for s in sessions) == [
        SessionState.COMPLETED,
        SessionState.NEEDS_HUMAN_REVIEW,
    ]
    # Two answers disagree between the passes; reconcile put them up for review.
    flagged = await db_session.scalar(
        select(func.count()).select_from(Evaluation).where(Evaluation.needs_review)
    )
    assert flagged == 2
    assert await db_session.scalar(select(func.count()).select_from(User)) == 2


async def test_demo_login_is_off_unless_enabled(client: AsyncClient):
    resp = await client.post(f"{API}/auth/demo", json={"role": "candidate"})
    assert resp.status_code == 404


async def test_the_candidate_demo_opens_a_finished_report(client: AsyncClient, demo_on):
    headers, next_page = await _demo_headers(client, "candidate")
    assert next_page.startswith("/reports/")
    session_id = next_page.removeprefix("/reports/")

    me = (await client.get(f"{API}/auth/me", headers=headers)).json()
    assert (me["email"], me["is_demo"]) == (DEMO_CANDIDATE_EMAIL, True)

    report = await client.get(f"{API}/sessions/{session_id}/report", headers=headers)
    assert report.status_code == 200
    assert "PostgreSQL" in report.json()["gaps"]

    skills = (await client.get(f"{API}/skill-map", headers=headers)).json()
    assert skills["skills"]
    assert {s["name"] for s in skills["not_assessed"]} >= {"AWS", "React"}


async def test_the_demo_cannot_write_anything(client: AsyncClient, demo_on):
    headers, _ = await _demo_headers(client, "candidate")
    resp = await client.post(f"{API}/resumes", json={"text": "python"}, headers=headers)
    assert resp.status_code == 403
    assert resp.json()["detail"] == READ_ONLY_DETAIL

    recruiter_headers, next_page = await _demo_headers(client, "recruiter")
    assert next_page == "/recruiter/review"
    queue = (await client.get(f"{API}/recruiter/evaluations", headers=recruiter_headers)).json()
    override = await client.post(
        f"{API}/recruiter/evaluations/{queue['items'][0]['id']}/override",
        json={"final_score": 1.0, "note": "x"},
        headers=recruiter_headers,
    )
    assert override.status_code == 403


async def test_the_demo_recruiter_never_sees_real_candidates(
    auth_client: AsyncClient, demo_on, db_session
):
    # A real candidate's interview exists alongside the demo.
    rid = (await auth_client.post(f"{API}/resumes", json={"text": "python"})).json()["id"]
    real_sid = (await auth_client.post(f"{API}/sessions", json={"resume_id": rid})).json()["id"]
    real_user = await db_session.scalar(select(User).where(User.email == "cand@example.com"))

    headers, _ = await _demo_headers(auth_client, "recruiter")
    sessions = (await auth_client.get(f"{API}/recruiter/sessions", headers=headers)).json()
    assert {s["candidate_email"] for s in sessions} == {DEMO_CANDIDATE_EMAIL}

    queue = (await auth_client.get(f"{API}/recruiter/evaluations", headers=headers)).json()
    assert queue["total"] == 2
    assert {i["candidate_email"] for i in queue["items"]} == {DEMO_CANDIDATE_EMAIL}

    hidden = [
        f"{API}/recruiter/sessions/{real_sid}",
        f"{API}/recruiter/sessions/{real_sid}/report.pdf",
        f"{API}/recruiter/candidates/{real_user.id}/skill-map",
    ]
    for url in hidden:
        assert (await auth_client.get(url, headers=headers)).status_code == 404, url

    # The demo's own data opens, with the integrity signal on the pasted answer.
    demo_sid = next(s["id"] for s in sessions if s["state"] == "NEEDS_HUMAN_REVIEW")
    detail = (
        await auth_client.get(f"{API}/recruiter/sessions/{demo_sid}", headers=headers)
    ).json()
    assert detail["integrity_flag"] is True


async def test_a_real_recruiter_still_sees_everyone(
    auth_client: AsyncClient, recruiter, db_session, demo_on
):
    await seed_demo(db_session)
    await db_session.commit()
    rid = (await auth_client.post(f"{API}/resumes", json={"text": "python"})).json()["id"]
    await auth_client.post(f"{API}/sessions", json={"resume_id": rid})

    headers = await recruiter("boss@example.com")
    sessions = (await auth_client.get(f"{API}/recruiter/sessions", headers=headers)).json()
    assert {s["candidate_email"] for s in sessions} == {DEMO_CANDIDATE_EMAIL, "cand@example.com"}


@pytest.mark.parametrize("email", [DEMO_CANDIDATE_EMAIL, DEMO_RECRUITER_EMAIL])
async def test_nobody_can_register_as_a_demo_account(client: AsyncClient, email):
    resp = await client.post(
        f"{API}/auth/register", json={"email": email, "password": "hunter2secret"}
    )
    assert resp.status_code == 409


async def test_a_real_users_is_demo_is_false(auth_client: AsyncClient):
    me = (await auth_client.get(f"{API}/auth/me")).json()
    assert me["is_demo"] is False
    assert uuid.UUID(me["id"])
