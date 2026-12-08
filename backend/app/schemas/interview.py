"""Wire schemas for the interview flow (resumes, sessions, questions, answers, report)."""

from __future__ import annotations

import uuid
from datetime import datetime
from typing import Annotated, Literal

from pydantic import BaseModel, ConfigDict, Field, StringConstraints

from app.models.resume import ParseStatus
from app.models.session import SessionState

# --- Resumes ---

class ResumeCreate(BaseModel):
    # Phase 2 accepts raw text; file upload arrives in Phase 5.
    text: str = Field(min_length=1)
    mime: str = "text/plain"


class SkillRead(BaseModel):
    model_config = ConfigDict(from_attributes=True)
    name: str
    confidence: float
    evidence_span: str


class ResumeRead(BaseModel):
    model_config = ConfigDict(from_attributes=True)
    id: uuid.UUID
    parse_status: ParseStatus
    # Populated only when parse_status is `failed`. The UI shows this instead of
    # a generic timeout, so the person knows whether to retry or to wait.
    failure_reason: str | None = None
    skills: list[SkillRead] = []


# --- Sessions ---

class SessionCreate(BaseModel):
    resume_id: uuid.UUID
    # Optional. When present, question generation targets the requirements the
    # resume does not evidence rather than the skills it does — an interview
    # that asks about what is already on the page is largely wasted.
    job_description: str | None = Field(default=None, max_length=20_000)


class SessionRead(BaseModel):
    model_config = ConfigDict(from_attributes=True)
    id: uuid.UUID
    state: SessionState
    expires_at: datetime | None = None
    failure_reason: str | None = None
    # Why it is waiting, e.g. for the AI provider's quota to reset.
    status_note: str | None = None
    answered: int = 0
    total_questions: int = 0
    # Distinct question topics, in question order — what the interview covers.
    topics: list[str] = []
    created_at: datetime | None = None
    # Last state change; for a finished session, roughly when it finished.
    updated_at: datetime | None = None


class SessionSummary(SessionRead):
    """One row of the candidate's own interview list."""

    created_at: datetime
    # The report's overall score, once one exists.
    overall: float | None = None


# --- Questions ---

class QuestionRead(BaseModel):
    model_config = ConfigDict(from_attributes=True)
    id: uuid.UUID
    ordinal: int
    text: str
    difficulty: str
    topic: str


# --- Answers ---

class AnswerCreate(BaseModel):
    question_id: uuid.UUID
    text: str = Field(min_length=1)
    time_taken_ms: int | None = None
    paste_events: int = 0
    keystroke_count: int | None = None


class TranscriptRead(BaseModel):
    """A draft for the candidate to check and edit — not yet an answer."""

    text: str
    duration_seconds: float
    language: str


class FeaturesRead(BaseModel):
    """Optional capabilities this server offers, so the UI hides what it lacks."""

    voice_answers: bool
    voice_max_seconds: int


class AnswerRead(BaseModel):
    model_config = ConfigDict(from_attributes=True)
    id: uuid.UUID
    question_id: uuid.UUID
    submitted_at: datetime


# --- Report ---

class ReportRead(BaseModel):
    model_config = ConfigDict(from_attributes=True)
    id: uuid.UUID
    overall: float
    per_topic: dict
    strengths: list[str]
    gaps: list[str]
    # True once a recruiter has overridden any score in this session — the
    # numbers above already include that human decision.
    human_reviewed: bool = False
    # Passages behind the weakest topics, so a report doubles as a study plan.
    # Drawn from citations already on the questions — never retrieved afresh,
    # so a report shows what the interview actually used.
    study_links: list[StudyLink] = Field(default_factory=list)
    # The public link, when the candidate has shared this report.
    share_token: str | None = None
    shared_at: datetime | None = None


# --- Recruiter / human-review queue ---

class RecruiterSessionRead(BaseModel):
    model_config = ConfigDict(from_attributes=True)
    id: uuid.UUID
    user_id: uuid.UUID
    candidate_email: str
    state: SessionState
    created_at: datetime
    # Advisory: at least one answer tripped an integrity signal.
    integrity_flag: bool = False


class EvaluationReviewRead(BaseModel):
    id: uuid.UUID
    answer_id: uuid.UUID
    session_id: uuid.UUID
    candidate_email: str
    topic: str
    question_text: str
    answer_text: str
    final_score: float
    deterministic_score: float
    confidence: float
    needs_review: bool
    run_count: int
    # The reviewer judges against the same passages the grader was given.
    # Without them the screen asks a human to second-guess a decision while
    # withholding the evidence it was made from.
    grounded: bool = False
    # Why: one of `GroundingStatus`. Tells "the corpus did not cover this"
    # apart from "retrieval was off" and "the model cited nothing it was given".
    grounding_status: str = "unknown"
    sources: list[CitedSourceRead] = Field(default_factory=list)
    expected_concepts: list[str] = Field(default_factory=list)
    # concept -> the answer sentence the rule-based pass matched to it.
    concept_evidence: dict[str, str] = Field(default_factory=dict)


class EvaluationReviewPage(BaseModel):
    """A page of the queue plus the size of the whole queue, so the UI can say
    "37 waiting" while showing 20."""

    items: list[EvaluationReviewRead]
    total: int


class EvaluationDetail(BaseModel):
    model_config = ConfigDict(from_attributes=True)
    id: uuid.UUID
    deterministic_score: float
    final_score: float
    confidence: float
    needs_review: bool
    run_count: int
    # The LLM's rubric (correctness / depth / clarity), 0..1 each.
    llm_scores: dict
    overridden_by_id: uuid.UUID | None
    override_note: str | None
    # The reconciled score before a recruiter changed it.
    original_final_score: float | None = None
    # concept -> the answer sentence the rule-based pass matched to it.
    concept_evidence: dict[str, str] | None = None


class IntegritySignalRead(BaseModel):
    """An advisory hint — never a verdict, never applied to a score."""

    model_config = ConfigDict(from_attributes=True)
    code: Literal["mostly_pasted", "too_fast", "prompt_injection"]
    detail: str


class AnswerDetail(BaseModel):
    model_config = ConfigDict(from_attributes=True)
    id: uuid.UUID
    text: str
    submitted_at: datetime
    time_taken_ms: int | None
    paste_events: int
    keystroke_count: int | None
    evaluation: EvaluationDetail | None = None
    # Characters the server matched to this question's voice transcripts.
    dictated_chars: int = 0
    integrity: list[IntegritySignalRead] = []


class CitedSourceRead(BaseModel):
    """A passage a question was grounded in.

    `text` is included so a reviewer can judge against the same material the
    grader saw without a second request — the point of showing a citation is
    that it can be checked, and a link nobody follows is not a check.
    """

    model_config = ConfigDict(from_attributes=True)
    chunk_id: uuid.UUID
    topic: str
    heading_path: str
    text: str
    document_title: str
    url: str
    #: Non-empty only where the source licence requires visible attribution.
    license: str


class StudyLink(BaseModel):
    """A passage behind a concept the candidate missed."""

    topic: str
    heading_path: str
    document_title: str
    url: str


class QuestionDetail(BaseModel):
    id: uuid.UUID
    ordinal: int
    topic: str
    difficulty: str
    text: str
    expected_concepts: list[str]
    # Whether the answer key came from cited passages or from model memory.
    # Shown explicitly rather than inferred from `sources` being empty, so an
    # ungrounded question is labelled instead of just looking unremarkable.
    grounded: bool = False
    # Why: one of `GroundingStatus`. Tells "the corpus did not cover this"
    # apart from "retrieval was off" and "the model cited nothing it was given".
    grounding_status: str = "unknown"
    sources: list[CitedSourceRead] = Field(default_factory=list)
    # A list, not a single answer: the database allows more than one per
    # question, and a review screen should show what is stored, not hide it.
    answers: list[AnswerDetail]


class RecruiterSessionDetail(BaseModel):
    """Everything a reviewer needs about one interview, in one response."""

    id: uuid.UUID
    user_id: uuid.UUID
    candidate_email: str
    state: SessionState
    created_at: datetime
    expires_at: datetime | None
    failure_reason: str | None
    job_description: str | None = None
    # Requirements the resume did not evidence, as computed at generation time.
    # Stored rather than recomputed so this shows what the questions actually
    # targeted, not what they would target against today's thresholds.
    jd_gaps: list[str] = Field(default_factory=list)
    # Signals on the résumé the questions were generated from — today only
    # `prompt_injection`. Advisory, like the per-answer ones.
    resume_integrity: list[IntegritySignalRead] = Field(default_factory=list)
    questions: list[QuestionDetail]
    report: ReportRead | None
    integrity_flag: bool = False


class OverrideRequest(BaseModel):
    final_score: float = Field(ge=0.0, le=1.0)
    note: str | None = None


class OverrideResult(BaseModel):
    model_config = ConfigDict(from_attributes=True)
    id: uuid.UUID
    final_score: float
    needs_review: bool
    overridden_by_id: uuid.UUID | None
    # Where the session stands after the report was rebuilt — COMPLETED once
    # the last flagged answer in it has been cleared.
    session_state: SessionState | None = None


# --- Skill evidence map ---

class ConceptEvidence(BaseModel):
    """One expected concept and how far the answer covered it (0..1)."""

    concept: str
    covered: float


class QuestionEvidence(BaseModel):
    """A graded question behind a skill's current status."""

    question_id: uuid.UUID
    session_id: uuid.UUID
    text: str
    score: float
    concepts: list[ConceptEvidence]
    # The passages the question was built from. Filled only when a concept was
    # missed: they are there to read up from, not to decorate a good answer.
    sources: list[CitedSourceRead] = Field(default_factory=list)


class SkillAttempt(BaseModel):
    """A skill's score in one interview."""

    session_id: uuid.UUID
    assessed_at: datetime
    score: float


class SkillEvidence(BaseModel):
    name: str
    # From the most recent interview that asked about the skill, with the
    # report's own cut-offs. Latest rather than average, so practising a weak
    # skill moves it instead of being held down by the first attempt forever.
    status: Literal["demonstrated", "developing", "weak"]
    score: float
    best: float
    # The interview before the latest, when there was one.
    previous: float | None = None
    sessions: int
    answers: int
    last_assessed_at: datetime
    # An answer behind the latest score is still waiting for a recruiter.
    needs_review: bool = False
    # Oldest first.
    history: list[SkillAttempt]
    # The latest interview's questions on this skill.
    evidence: list[QuestionEvidence]


class UnassessedSkill(BaseModel):
    """On the résumé, never graded: a claim with no evidence either way."""

    name: str
    confidence: float
    evidence_span: str


class SkillMapRead(BaseModel):
    # Set on the recruiter's copy only.
    candidate_email: str | None = None
    # Interviews with at least one graded answer.
    sessions_assessed: int
    # Weakest first.
    skills: list[SkillEvidence]
    not_assessed: list[UnassessedSkill]


# --- Recruiter / cost ledger ---

class LLMCallRead(BaseModel):
    model_config = ConfigDict(from_attributes=True)
    id: uuid.UUID
    session_id: uuid.UUID | None
    provider: str
    model: str
    prompt_tokens: int
    completion_tokens: int
    cost_estimate: float
    latency_ms: int
    status: str
    created_at: datetime


class CostSummary(BaseModel):
    """Today's spend, read off the same ledger the budget guard enforces against."""

    tokens_today: int
    spend_today: float
    calls_today: int
    failed_today: int
    daily_token_budget: int
    recent: list[LLMCallRead]


# --- Practice, sharing, calibration ---


Topic = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=80)]


class PracticeCreate(BaseModel):
    """A practice interview on chosen topics, from the user's latest résumé."""

    topics: list[Topic] = Field(min_length=1, max_length=5)


class ShareRead(BaseModel):
    token: str
    shared_at: datetime


class SharedReportRead(BaseModel):
    """What a public share link shows: scores only. No answers, no email,
    no integrity signals."""

    overall: float
    per_topic: dict[str, float]
    strengths: list[str]
    gaps: list[str]
    human_reviewed: bool
    questions: int
    completed_at: datetime


class CalibrationTopic(BaseModel):
    topic: str
    overrides: int
    #: Mean of (human - original): positive means people score higher.
    mean_shift: float


class CalibrationOverride(BaseModel):
    evaluation_id: uuid.UUID
    session_id: uuid.UUID
    topic: str
    original: float | None
    human: float
    rule_based: float
    model: float | None
    note: str | None
    at: datetime


class CalibrationRead(BaseModel):
    """How far recruiters move the graders, from overrides already recorded."""

    graded: int
    overridden: int
    #: Mean |human - score| against each grader and the reconciled score.
    mean_abs_vs_original: float | None
    mean_abs_vs_rule_based: float | None
    mean_abs_vs_model: float | None
    by_topic: list[CalibrationTopic]
    recent: list[CalibrationOverride]
