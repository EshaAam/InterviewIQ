"""The public demo: a read-only candidate and recruiter with finished interviews.

Visitors to the live site can open a real report, the skill map and the review
queue without signing up, waiting for the AI or spending any quota. Everything
here is written straight to the database. No model is called and no task is
queued.

The data is fixed and labelled as a demo, but it goes through the same rules
as a real interview: each final score comes from `scoring.reconcile`, each
report from `pipeline.summarize`, and the integrity signals are computed from
the stored telemetry like any other answer's. Questions cite real
knowledge-base passages when the knowledge base is loaded.

Safety, enforced elsewhere:
- `deps.get_current_user` refuses every write from a demo account.
- Recruiter routes show a demo recruiter only the demo candidates.
- Registration refuses the demo emails.
"""

from __future__ import annotations

import re
import secrets
import uuid
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta

from sqlalchemy import delete, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import settings
from app.core.demo import (
    DEMO_CANDIDATE_EMAIL,
    DEMO_EMAILS,
    DEMO_RECRUITER_EMAIL,
    is_demo_email,
)
from app.core.security import hash_password
from app.models import (
    Answer,
    Evaluation,
    ExtractedSkill,
    InterviewSession,
    KBChunk,
    KBDocument,
    Question,
    Report,
    Resume,
    SessionState,
    User,
)
from app.models.question import GroundingStatus
from app.models.resume import ParseStatus
from app.models.user import UserRole
from app.services.citations import text_hash
from app.services.grading import split_sentences
from app.services.pipeline import summarize
from app.services.scoring import llm_coverage_score, reconcile

#: Bump whenever the content below changes. A deployed demo seeded with an
#: older version is replaced at the next startup: free hosts have no shell to
#: run `seed-demo --reset` on.
DEMO_VERSION = "demo-v2"

_RESUME = """Alex Morgan — Backend Engineer

Three years building Python services. Designed REST APIs in FastAPI backed by
PostgreSQL, with Redis for caching and rate limiting and Celery workers for
background jobs. Containerised every service with Docker and ran them on AWS.
Some frontend work in React and TypeScript for internal dashboards.

- Cut p95 latency of the orders API from 900 ms to 180 ms by adding composite
  indexes and removing an N+1 query.
- Moved PDF generation to a Celery queue with idempotent tasks.
- Introduced a Redis token-bucket rate limiter for the public API.
"""

# (name, confidence, evidence) as a model would extract them.
_SKILLS = [
    ("Python", 0.95, "Three years building Python services"),
    ("FastAPI", 0.92, "Designed REST APIs in FastAPI"),
    ("PostgreSQL", 0.9, "backed by PostgreSQL"),
    ("Redis", 0.86, "Redis for caching and rate limiting"),
    ("Celery", 0.82, "Celery workers for background jobs"),
    ("Docker", 0.84, "Containerised every service with Docker"),
    ("AWS", 0.62, "ran them on AWS"),
    ("React", 0.58, "Some frontend work in React"),
    ("TypeScript", 0.55, "React and TypeScript for internal dashboards"),
]


@dataclass(frozen=True)
class _QA:
    topic: str
    text: str
    concepts: tuple[str, ...]
    reference: str
    answer: str
    # The grader's coverage, one value per concept (its first run).
    coverage: tuple[float, ...]
    # The embedding pass: the share of concepts it found in the answer.
    deterministic: float
    # Re-run scores, only where the first run disagreed with the anchor.
    reruns: tuple[float, ...] = ()
    clarity: float = 0.8
    seconds: int = 240
    # Typed share of the answer; below 0.4 is flagged as mostly pasted.
    typed_share: float = 1.0
    pastes: int = 0
    # (kb topic, heading words) to cite, when the knowledge base is loaded.
    source: tuple[str, str] | None = None
    difficulty: str = "medium"
    # (human score, note): a recruiter already reviewed this answer.
    override: tuple[float, str] | None = None


_FIRST = [
    _QA(
        "Python",
        "When would you use a generator in Python instead of building a list, and "
        "what is the catch?",
        (
            "yield produces values lazily",
            "constant memory for large sequences",
            "a generator can be consumed only once",
            "generator expressions",
        ),
        "A generator yields values one at a time on demand, so memory stays constant "
        "however long the sequence. It can be iterated only once. Generator "
        "expressions give the same laziness inline.",
        "A generator function uses yield, so it hands back one value at a time and "
        "only computes the next when asked. I used one to stream a 4 GB CSV export "
        "row by row; building a list would have loaded the whole file into memory, "
        "whereas the generator kept memory flat. The catch is that it is exhausted "
        "after one pass, so if two consumers need the data you have to recreate it "
        "or materialise it. For simple cases a generator expression in parentheses "
        "does the same thing.",
        (1.0, 0.9, 0.85, 0.6),
        0.75,
        source=("python", "Generators"),
    ),
    _QA(
        "FastAPI",
        "How do dependencies with `yield` work in FastAPI, and what would you use "
        "one for?",
        (
            "Depends declares a dependency",
            "code before yield runs before the handler",
            "code after yield runs after the response",
            "per-request database session",
        ),
        "A dependency declared with Depends is resolved per request. With yield, the "
        "code before it runs before the handler and the code after it runs once the "
        "response is done, which is how a database session is opened and closed per "
        "request.",
        "You declare it with Depends in the path operation's parameters. In a "
        "dependency that yields, everything before the yield runs first, the yielded "
        "value is injected into the handler, and the cleanup after the yield runs "
        "when the request is finished. Our get_db dependency opens an async session, "
        "yields it, and commits or rolls back afterwards, so no route has to manage "
        "sessions itself.",
        (1.0, 0.9, 0.75, 0.9),
        0.75,
        source=("fastapi", "yield"),
    ),
    _QA(
        "PostgreSQL",
        "A query filtering orders by customer and date is slow. How do indexes "
        "help, and what do they cost?",
        (
            "B-tree lookup instead of a sequential scan",
            "composite index column order",
            "slower writes to maintain the index",
            "check the plan with EXPLAIN",
        ),
        "A B-tree index lets the planner find matching rows without a sequential "
        "scan. For two filters a composite index works, with the equality column "
        "first. Every write must update the index, so it slows inserts and takes "
        "space. EXPLAIN ANALYZE confirms the plan uses it.",
        "I would add an index on the columns being filtered so the database does not "
        "have to read the whole table. Indexes make reads faster. I would probably "
        "add one on customer_id and one on created_at.",
        (0.75, 0.2, 0.0, 0.0),
        0.25,
        clarity=0.7,
        seconds=150,
        source=("sql", "Indexes"),
        override=(
            0.3,
            "Knows an index avoids a full scan, but no composite index, write cost or "
            "EXPLAIN. Partial credit.",
        ),
    ),
    _QA(
        "Docker",
        "What is a multi-stage Docker build for?",
        (
            "build tools in an earlier stage",
            "copy only artefacts into the final image",
            "smaller runtime image",
            "smaller attack surface",
        ),
        "The build stage has the compilers and dev dependencies; the final stage "
        "copies only the built artefacts. The result is a smaller image that ships "
        "fewer tools an attacker could use.",
        "You build in one stage that has all the compilers and dev dependencies, "
        "then start a second FROM with a slim base and COPY --from the first stage "
        "only what you need to run, like the installed virtualenv. Our API image "
        "went from about 1.1 GB to 180 MB that way, and it no longer ships gcc.",
        (1.0, 0.95, 0.9, 0.5),
        0.75,
        source=("docker-git", "multi-stage"),
    ),
    _QA(
        "Redis",
        "How would you put a Redis cache in front of a slow, read-heavy endpoint, "
        "and how do you stop it serving stale data?",
        (
            "cache-aside pattern",
            "time-to-live expiry",
            "invalidate on write",
            "cache stampede protection",
        ),
        "Cache-aside: read Redis first, on a miss read the database and store the "
        "result. Bound staleness with a TTL and delete the key when the data "
        "changes. Protect hot keys from a stampede with a lock or early refresh.",
        "Check Redis first and if the key is missing, query Postgres and SET the "
        "result with an expiry, maybe five minutes. The expiry means data is never "
        "older than that. If it has to be fresher you could lower the TTL.",
        (0.9, 0.85, 0.2, 0.0),
        0.5,
        clarity=0.75,
        seconds=180,
        source=("system-design", "Caching"),
    ),
]

_SECOND = [
    _QA(
        "PostgreSQL",
        "Two requests read a balance and then update it at the same time. What can "
        "go wrong, and how do you prevent it in PostgreSQL?",
        (
            "lost update race condition",
            "transactions and isolation levels",
            "SELECT FOR UPDATE row lock",
            "atomic UPDATE with an expression",
        ),
        "Both read the same value and the second write overwrites the first: a lost "
        "update. Lock the row with SELECT ... FOR UPDATE inside a transaction, use a "
        "stricter isolation level and retry, or make it one atomic UPDATE balance = "
        "balance - x.",
        "That is a lost update: both transactions read 100, both write their own "
        "result, and one change disappears. Inside a transaction I would SELECT the "
        "row FOR UPDATE so the second request blocks until the first commits. Even "
        "simpler, if it is just arithmetic, do it in one statement: UPDATE accounts "
        "SET balance = balance - 30 WHERE id = 1, which is atomic. Serializable "
        "isolation also catches it but then you need retry logic.",
        (1.0, 0.85, 1.0, 0.9),
        1.0,
        seconds=300,
        source=("sql", "FOR UPDATE"),
    ),
    _QA(
        "Redis",
        "Design a per-user rate limiter for a public API using Redis.",
        (
            "fixed or sliding window counter",
            "atomic INCR with expiry",
            "shared state across API instances",
            "return 429 with Retry-After",
        ),
        "Keep a counter per user and window in Redis, incremented atomically with "
        "INCR and given an expiry (or a sliding window with a sorted set). Redis is "
        "shared by every API instance. Over the limit, return 429 with Retry-After.",
        "Key per user and minute, like rl:{user}:{minute}. INCR it and set EXPIRE "
        "on first use, and if the count is over the limit return 429 with a "
        "Retry-After header. It has to live in Redis rather than in memory because "
        "we run several API instances. A fixed window allows bursts at the boundary, "
        "so for the public API I used a token bucket in a Lua script so the read and "
        "update are atomic.",
        (0.9, 1.0, 0.9, 0.85),
        1.0,
        seconds=330,
        source=("system-design", "Rate limiting"),
    ),
    _QA(
        "Celery",
        "A Celery task that charges a customer is sometimes delivered twice. How do "
        "you make that safe?",
        (
            "at-least-once delivery",
            "idempotent task design",
            "idempotency key checked before acting",
            "acks_late and visibility timeout",
        ),
        "Brokers deliver at least once, so a task can run twice. Make the task "
        "idempotent: record an idempotency key with a unique constraint and skip "
        "work already done. acks_late redelivers after a crash, which is why "
        "idempotency is required, not optional.",
        "You can't rule out duplicates, the broker only promises a message arrives, "
        "not that it arrives once, and with acknowledge-late a worker dying mid-task "
        "means it runs again. So the task itself has to be safe to repeat: pass a "
        "payment reference into the task, insert it into a payments table with a "
        "unique constraint first, and if the insert conflicts the charge already "
        "happened, so return without calling the provider again.",
        # The grader reads the paraphrase as covering everything; the embedding
        # pass misses it. A human decides.
        (0.9, 0.85, 0.8, 0.75),
        0.25,
        reruns=(0.8, 0.85),
        seconds=360,
        source=("system-design", "idempotency"),
    ),
    _QA(
        "Docker",
        "How do Docker layers and the build cache work, and how should you order a "
        "Dockerfile?",
        (
            "each instruction creates a layer",
            "a changed layer invalidates later layers",
            "copy dependency files before source code",
            "faster rebuilds",
        ),
        "Each instruction is a cached layer; changing one rebuilds every layer after "
        "it. Copy the dependency manifest and install before copying the source, so "
        "code edits reuse the cached dependency layer.",
        "Every instruction in a Dockerfile creates an immutable layer, and Docker "
        "caches each one keyed on the instruction and its inputs. When a layer "
        "changes, all subsequent layers are invalidated and rebuilt. Therefore you "
        "should copy dependency manifests such as requirements.txt or package.json "
        "and install dependencies before copying the application source code, so "
        "that source changes do not invalidate the dependency installation layer, "
        "resulting in significantly faster rebuilds.",
        (1.0, 1.0, 0.95, 0.9),
        0.5,
        reruns=(0.95, 0.9),
        seconds=55,
        typed_share=0.12,
        pastes=1,
        source=("docker-git", "layers"),
    ),
    _QA(
        "FastAPI",
        "FastAPI has BackgroundTasks. When is that enough, and when do you need a "
        "real task queue?",
        (
            "BackgroundTasks run in the same process after the response",
            "lost if the process restarts",
            "a queue gives durability and retries",
            "separate workers scale independently",
        ),
        "BackgroundTasks run in the API process after the response is sent: fine for "
        "small, losable work. They vanish on a restart and cannot retry. A broker "
        "plus workers (Celery, RQ) gives durability, retries and independent "
        "scaling.",
        "BackgroundTasks runs after the response but in the same process, so it's "
        "fine for sending a notification email you can afford to lose. If the "
        "process restarts the work is gone, and there are no retries. For PDF "
        "generation we moved to Celery so jobs survive restarts and retry with "
        "backoff.",
        (1.0, 0.9, 0.85, 0.3),
        0.75,
        seconds=260,
        source=("fastapi", "Background tasks"),
    ),
]


#: Fixed so the demo's public link survives a reseed: /r/alex-morgan-sample.
DEMO_SHARE_TOKEN = "alex-morgan-sample"

_WORD = re.compile(r"[a-z0-9]{4,}")


def _stems(text: str) -> set[str]:
    return {w.rstrip("s") for w in _WORD.findall(text.lower())}


def _matched_sentences(qa: _QA) -> dict[str, str]:
    """The highlight for each concept the demo answer covers.

    Live grading finds these with the embedding model (`grading.concept_evidence`).
    The seed runs in the API process, which does not load that model, so the
    demo picks the sentence sharing the most words with the concept instead.
    """
    sentences = split_sentences(qa.answer)
    if not sentences:
        return {}
    candidates: list[tuple[int, str, str]] = []
    for concept in qa.concepts:
        want = _stems(concept)
        best = max(sentences, key=lambda s: len(want & _stems(s)))
        if overlap := len(want & _stems(best)):
            candidates.append((overlap, concept, best))
    # The highlights are the rule-based pass's view, so show as many concepts
    # as its score says it found (0.25 of four is one), strongest matches first.
    keep = round(qa.deterministic * len(qa.concepts))
    candidates.sort(key=lambda c: -c[0])
    return {concept: sentence for _, concept, sentence in candidates[:keep]}


async def _kb_snapshot(db: AsyncSession, topic: str, words: str) -> dict | None:
    """A cited passage from the knowledge base, if it is loaded."""
    row = (
        await db.execute(
            select(KBChunk, KBDocument)
            .join(KBDocument, KBChunk.document_id == KBDocument.id)
            .where(KBDocument.topic == topic, KBChunk.heading_path.ilike(f"%{words}%"))
            .order_by(KBChunk.ordinal)
            .limit(1)
        )
    ).first()
    if row is None:
        return None
    chunk, document = row
    return {
        "chunk_id": str(chunk.id),
        "topic": chunk.topic,
        "heading_path": chunk.heading_path,
        "text": chunk.text,
        "text_hash": text_hash(chunk.text),
        "source": document.source,
        "document_title": document.title,
        "document_hash": document.content_hash,
        "url": document.url,
        "license": document.license,
    }


async def _add_interview(
    db: AsyncSession,
    *,
    user_id: uuid.UUID,
    resume_id: uuid.UUID,
    items: list[_QA],
    started: datetime,
    reviewer_id: uuid.UUID,
    share_token: str | None = None,
) -> InterviewSession:
    session = InterviewSession(
        user_id=user_id,
        resume_id=resume_id,
        state=SessionState.EVALUATING,  # settled below, once graded
        created_at=started,
        expires_at=started + timedelta(minutes=45),
        prompt_version=DEMO_VERSION,
        model_name=DEMO_VERSION,
    )
    db.add(session)
    await db.flush()

    per_topic: dict[str, list[float]] = {}
    needs_review = False
    clock = started + timedelta(minutes=2)
    for ordinal, qa in enumerate(items):
        snapshot = await _kb_snapshot(db, *qa.source) if qa.source else None
        if snapshot:
            status = GroundingStatus.GROUNDED
        elif settings.RAG_ENABLED:
            status = GroundingStatus.NOT_COVERED
        else:
            status = GroundingStatus.RAG_DISABLED
        question = Question(
            session_id=session.id,
            ordinal=ordinal,
            text=qa.text,
            difficulty=qa.difficulty,
            topic=qa.topic,
            expected_concepts=list(qa.concepts),
            reference_answer=qa.reference,
            prompt_version=DEMO_VERSION,
            source_chunk_ids=[snapshot["chunk_id"]] if snapshot else [],
            grounded=snapshot is not None,
            grounding_status=status,
            source_snapshots=[snapshot] if snapshot else [],
            created_at=started,
        )
        db.add(question)
        await db.flush()

        clock += timedelta(seconds=qa.seconds)
        answer = Answer(
            question_id=question.id,
            text=qa.answer,
            submitted_at=clock,
            idempotency_key=f"demo-{ordinal}",
            time_taken_ms=qa.seconds * 1000,
            paste_events=qa.pastes,
            keystroke_count=round(len(qa.answer) * qa.typed_share),
            created_at=clock,
        )
        db.add(answer)
        await db.flush()

        first = llm_coverage_score(list(qa.coverage))
        reviewed = qa.override is not None
        result = reconcile(
            [first, *qa.reruns],
            qa.deterministic,
            threshold=settings.EVAL_DIVERGENCE_THRESHOLD,
        )
        db.add(
            Evaluation(
                answer_id=answer.id,
                concept_coverage=dict(zip(qa.concepts, qa.coverage, strict=True)),
                llm_scores={
                    "correctness": round(first, 3),
                    "depth": round(first * 0.9, 3),
                    "clarity": qa.clarity,
                },
                deterministic_score=qa.deterministic,
                final_score=qa.override[0] if reviewed else result.final_score,
                original_final_score=result.final_score if reviewed else None,
                overridden_by_id=reviewer_id if reviewed else None,
                override_note=qa.override[1] if reviewed else None,
                confidence=result.confidence,
                needs_review=result.needs_review and not reviewed,
                concept_evidence=_matched_sentences(qa),
                model_name=DEMO_VERSION,
                temperature=0.0,
                prompt_version=DEMO_VERSION,
                run_count=result.run_count,
                created_at=clock + timedelta(minutes=3),
            )
        )
        needs_review = needs_review or (result.needs_review and not reviewed)
        per_topic.setdefault(qa.topic, []).append(
            qa.override[0] if reviewed else result.final_score
        )

    finished = clock + timedelta(minutes=3)
    shared = share_token is not None and not needs_review
    db.add(
        Report(
            session_id=session.id,
            created_at=finished,
            share_token=share_token if shared else None,
            shared_at=finished if shared else None,
            **summarize(per_topic),
        )
    )
    # Written directly: seeding a finished interview, not walking one through.
    session.state = (
        SessionState.NEEDS_HUMAN_REVIEW if needs_review else SessionState.COMPLETED
    )
    session.updated_at = finished
    await db.flush()
    return session


async def _ensure_user(db: AsyncSession, email: str, role: UserRole) -> tuple[User, bool]:
    user = await db.scalar(select(User).where(User.email == email))
    if user is not None:
        return user, False
    # A random password nobody knows: the only way in is POST /auth/demo.
    user = User(email=email, hashed_password=hash_password(secrets.token_urlsafe(32)), role=role)
    db.add(user)
    await db.flush()
    return user, True


async def seed_demo(db: AsyncSession, *, reset: bool = False) -> bool:
    """Create the demo accounts and their interviews. Idempotent.

    Returns True if interviews were written, False if they already existed.
    `reset` deletes the demo accounts (and, by cascade, everything they own)
    first. It happens on its own when the stored demo is an older DEMO_VERSION.
    """
    stored = await db.scalar(
        select(InterviewSession.prompt_version)
        .join(User, InterviewSession.user_id == User.id)
        .where(User.email == DEMO_CANDIDATE_EMAIL)
        .limit(1)
    )
    if reset or (stored is not None and stored != DEMO_VERSION):
        await db.execute(delete(User).where(User.email.in_(DEMO_EMAILS)))
        await db.flush()

    recruiter, _ = await _ensure_user(db, DEMO_RECRUITER_EMAIL, UserRole.recruiter)
    candidate, _ = await _ensure_user(db, DEMO_CANDIDATE_EMAIL, UserRole.candidate)
    existing = await db.scalar(
        select(InterviewSession.id).where(InterviewSession.user_id == candidate.id).limit(1)
    )
    if existing is not None:
        return False

    now = datetime.now(UTC)
    resume = Resume(
        user_id=candidate.id,
        file_uri="demo://alex-morgan-resume.txt",
        mime="text/plain",
        text_content=_RESUME,
        parse_status=ParseStatus.parsed,
        created_at=now - timedelta(days=15),
    )
    db.add(resume)
    await db.flush()
    for name, confidence, evidence in _SKILLS:
        db.add(
            ExtractedSkill(
                resume_id=resume.id, name=name, confidence=confidence, evidence_span=evidence
            )
        )

    await _add_interview(
        db, user_id=candidate.id, resume_id=resume.id, items=_FIRST,
        started=now - timedelta(days=14, hours=3),
        reviewer_id=recruiter.id, share_token=DEMO_SHARE_TOKEN,
    )
    await _add_interview(
        db, user_id=candidate.id, resume_id=resume.id, items=_SECOND,
        started=now - timedelta(days=2, hours=5),
        reviewer_id=recruiter.id,
    )
    return True


async def sample_session_id(db: AsyncSession) -> uuid.UUID | None:
    """The demo candidate's completed interview, the one to open first."""
    return await db.scalar(
        select(InterviewSession.id)
        .join(User, InterviewSession.user_id == User.id)
        .where(
            User.email == DEMO_CANDIDATE_EMAIL,
            InterviewSession.state == SessionState.COMPLETED,
        )
        .order_by(InterviewSession.created_at.desc())
        .limit(1)
    )


def is_demo_user(user: User | None) -> bool:
    return user is not None and is_demo_email(user.email)
