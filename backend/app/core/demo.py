"""Who the demo accounts are. No imports, so schemas and deps can both use it.

The accounts are identified by email rather than a column: they are created
only by `app.services.demo.seed_demo`, and registration refuses these emails,
so nobody can sign up as one.
"""

from __future__ import annotations

DEMO_CANDIDATE_EMAIL = "alex.morgan@example.com"
DEMO_RECRUITER_EMAIL = "demo.recruiter@example.com"

#: Candidates a demo recruiter may see. Real candidates are never among them.
DEMO_CANDIDATE_EMAILS = frozenset({DEMO_CANDIDATE_EMAIL})
DEMO_EMAILS = DEMO_CANDIDATE_EMAILS | {DEMO_RECRUITER_EMAIL}

READ_ONLY_DETAIL = (
    "This is a read-only demo account. Sign up free to run your own interview."
)


def is_demo_email(email: str | None) -> bool:
    return (email or "").strip().lower() in DEMO_EMAILS
