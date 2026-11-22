"""A built-in question bank for when the AI provider cannot be reached.

The free Gemini tier allows a handful of interviews a day. Past that, every
résumé used to fail with "come back later". This bank lets an interview go
ahead anyway: skills are read from the résumé by keyword, and questions are
drawn from a fixed, hand-written set. Grading still waits for the provider
(see `pipeline.hold_for_provider`), because a score is only trusted when both
passes agree.

Each question carries its expected concepts like a generated one, so the
deterministic pass and the review queue work on it unchanged. Questions are
marked `GroundingStatus.QUESTION_BANK`, so nobody mistakes one for a question
written from this candidate's résumé.
"""

from __future__ import annotations

import re
from dataclasses import dataclass

from app.schemas.pipeline import QUESTIONS_PER_INTERVIEW

#: Recorded as the session's model and the questions' prompt version.
BANK_VERSION = "question-bank-v1"


@dataclass(frozen=True)
class BankQuestion:
    text: str
    expected_concepts: tuple[str, ...]
    reference_answer: str
    difficulty: str = "medium"


@dataclass(frozen=True)
class BankTopic:
    name: str
    #: Lower-case terms that mark the skill on a résumé, matched as whole words.
    aliases: tuple[str, ...]
    questions: tuple[BankQuestion, ...]


_TOPICS: tuple[BankTopic, ...] = (
    BankTopic(
        "Python",
        ("python",),
        (
            BankQuestion(
                "What is a generator in Python, and when would you use one instead of "
                "building a list?",
                (
                    "yield produces values lazily",
                    "constant memory for large or infinite sequences",
                    "a generator can be consumed only once",
                    "generator expressions",
                ),
                "A generator function uses yield to produce values one at a time, only "
                "when asked. It suits large files or streams because memory stays "
                "constant, but it can be iterated only once. Generator expressions give "
                "the same laziness inline.",
            ),
            BankQuestion(
                "Explain what async and await do in Python, and when asyncio does not "
                "speed a program up.",
                (
                    "coroutines run on an event loop",
                    "await yields control during I/O waits",
                    "concurrency for I/O-bound work",
                    "CPU-bound work blocks the loop",
                ),
                "async def defines a coroutine; await suspends it while it waits on I/O, "
                "letting the event loop run others. That gives concurrency for I/O-bound "
                "work such as network calls, but CPU-bound code blocks the single loop "
                "and needs processes or threads instead.",
            ),
        ),
    ),
    BankTopic(
        "JavaScript",
        ("javascript", "ecmascript", "es6"),
        (
            BankQuestion(
                "How does the JavaScript event loop run asynchronous code? Explain where "
                "promises fit in.",
                (
                    "single-threaded call stack",
                    "task queue for callbacks",
                    "microtask queue for promises",
                    "microtasks run before the next task",
                ),
                "JavaScript runs on one call stack. Finished async work queues callbacks; "
                "promise reactions go to the microtask queue, which is drained completely "
                "after each task before the next task from the task queue runs.",
            ),
            BankQuestion(
                "What is a closure in JavaScript? Give a practical use.",
                (
                    "a function keeps access to its outer scope",
                    "variables live after the outer function returns",
                    "private state",
                    "closures in loops with let versus var",
                ),
                "A closure is a function that keeps access to the variables of the scope "
                "it was created in, even after that scope has returned. It gives private "
                "state such as counters or memoisation, and explains why let in a loop "
                "captures each iteration while var shares one binding.",
            ),
        ),
    ),
    BankTopic(
        "TypeScript",
        ("typescript",),
        (
            BankQuestion(
                "What is the difference between `unknown` and `any` in TypeScript, and "
                "how do you narrow a value of type unknown?",
                (
                    "any disables type checking",
                    "unknown must be narrowed before use",
                    "type guards such as typeof and instanceof",
                    "user-defined type predicates",
                ),
                "any turns checking off for that value; unknown accepts anything but "
                "allows nothing until it is narrowed with typeof, instanceof, in, or a "
                "user-defined type predicate. unknown is the safe choice for external data.",
            ),
            BankQuestion(
                "What are discriminated unions in TypeScript, and why are they useful?",
                (
                    "a shared literal tag field",
                    "narrowing with switch on the tag",
                    "exhaustiveness checking with never",
                    "modelling states that cannot coexist",
                ),
                "A discriminated union is a union of object types that share a literal "
                "field such as kind. Switching on it narrows each branch, a never check "
                "makes the switch exhaustive, and impossible state combinations cannot be "
                "represented.",
            ),
        ),
    ),
    BankTopic(
        "React",
        ("react", "react.js", "reactjs", "next.js", "nextjs"),
        (
            BankQuestion(
                "Why does React need a key on list items, and what goes wrong when you "
                "use the array index?",
                (
                    "keys identify items across renders",
                    "reconciliation matches elements by key",
                    "index keys break on reorder or insert",
                    "state attached to the wrong item",
                ),
                "Keys let reconciliation match each element to the same item between "
                "renders. With index keys, inserting or reordering shifts the keys, so "
                "component state and DOM such as input values end up on the wrong item.",
            ),
            BankQuestion(
                "When does useEffect run, and what is its cleanup function for?",
                (
                    "runs after render is committed",
                    "dependency array controls re-runs",
                    "cleanup runs before the next effect and on unmount",
                    "avoid stale closures and leaks",
                ),
                "useEffect runs after the render is committed to the screen and re-runs "
                "when a dependency changes. Its cleanup runs before the next run and on "
                "unmount, to cancel subscriptions, timers or requests so they do not leak "
                "or update stale state.",
            ),
        ),
    ),
    BankTopic(
        "SQL",
        ("sql", "postgresql", "postgres", "mysql", "sqlite", "mariadb"),
        (
            BankQuestion(
                "What does a database index speed up, and what does it cost?",
                (
                    "B-tree lookup instead of a full scan",
                    "faster reads on filtered or sorted columns",
                    "slower writes to maintain the index",
                    "extra storage",
                ),
                "An index, a B-tree by default, lets the planner find rows without "
                "scanning the whole table, which speeds filters, joins and sorts on that "
                "column. Every insert and update must also maintain it, and it takes "
                "storage, so index what queries actually use.",
            ),
            BankQuestion(
                "What is the N+1 query problem, and how do you fix it?",
                (
                    "one query for the list then one per row",
                    "latency grows with the number of rows",
                    "fix with a join or eager loading",
                    "batch with WHERE id IN",
                ),
                "N+1 is one query for a list and then one more per row to fetch related "
                "data, so latency grows with the row count. Fetch it in one go with a "
                "join or the ORM's eager loading, or batch the lookups with WHERE id IN.",
            ),
        ),
    ),
    BankTopic(
        "FastAPI",
        ("fastapi",),
        (
            BankQuestion(
                "How does dependency injection work in FastAPI? Give an example of a "
                "dependency that uses yield.",
                (
                    "Depends declares a dependency",
                    "dependencies resolved per request",
                    "yield for setup and teardown",
                    "database session closed after the response",
                ),
                "A parameter declared with Depends is resolved for each request, and "
                "dependencies can depend on others. A dependency that yields runs its "
                "setup before the handler and its teardown after, the usual way to open "
                "and close a database session per request.",
            ),
            BankQuestion(
                "In FastAPI, when should a path operation be `async def` and when plain "
                "`def`?",
                (
                    "async def runs on the event loop",
                    "blocking calls in async def stall every request",
                    "def runs in a thread pool",
                    "use async libraries for I/O",
                ),
                "async def handlers run on the event loop, so a blocking call inside one "
                "stalls every request. Plain def handlers run in a thread pool. Use async "
                "def with async libraries for I/O, and def when the code blocks.",
            ),
        ),
    ),
    BankTopic(
        "Django",
        ("django",),
        (
            BankQuestion(
                "What is the difference between select_related and prefetch_related in "
                "Django?",
                (
                    "select_related uses a SQL join",
                    "for foreign key and one-to-one",
                    "prefetch_related runs a second query",
                    "for many-to-many and reverse relations",
                ),
                "select_related follows foreign keys and one-to-one relations with a SQL "
                "join in the same query. prefetch_related runs a separate query per "
                "relation and joins in Python, which suits many-to-many and reverse "
                "relations. Both prevent N+1 queries.",
            ),
            BankQuestion(
                "How do Django migrations work, and how do you change a column safely on "
                "a live database?",
                (
                    "makemigrations generates migration files",
                    "migrate applies them in order",
                    "add a nullable column then backfill",
                    "split schema and data migrations",
                ),
                "makemigrations writes migration files from model changes and migrate "
                "applies them in dependency order. On a live database, add the new column "
                "as nullable, backfill it in a data migration, then add constraints, so "
                "old and new code both keep working.",
            ),
        ),
    ),
    BankTopic(
        "Node.js",
        ("node.js", "nodejs", "node", "express", "express.js"),
        (
            BankQuestion(
                "Node.js is single-threaded. How does it handle many concurrent requests, "
                "and what blocks it?",
                (
                    "event loop with non-blocking I/O",
                    "libuv thread pool for some work",
                    "CPU-heavy code blocks every request",
                    "worker threads or separate processes",
                ),
                "Node runs JavaScript on one thread but does I/O without blocking, so the "
                "event loop serves many requests while they wait. libuv uses a thread "
                "pool for file and crypto work. CPU-heavy code blocks every request and "
                "belongs in worker threads or another process.",
            ),
            BankQuestion(
                "How does middleware work in Express, and how should errors be handled?",
                (
                    "functions with req res and next",
                    "run in registration order",
                    "error middleware takes four arguments",
                    "pass errors to next",
                ),
                "Middleware are functions of req, res and next that run in the order they "
                "are registered, each ending the response or calling next. Errors are "
                "passed to next(err) and handled by middleware with four arguments, "
                "registered last.",
            ),
        ),
    ),
    BankTopic(
        "Docker",
        ("docker", "dockerfile", "docker compose", "docker-compose", "containers"),
        (
            BankQuestion(
                "How do Docker layers and the build cache work, and how should you order "
                "a Dockerfile to use them?",
                (
                    "each instruction creates a layer",
                    "a changed layer invalidates the ones after it",
                    "copy dependency files before source code",
                    "smaller images and faster rebuilds",
                ),
                "Each instruction produces a cached layer; when one changes, every later "
                "layer rebuilds. Copy the dependency manifest and install first, then the "
                "source, so code edits reuse the cached dependency layer and rebuilds are "
                "fast.",
            ),
            BankQuestion(
                "What is a multi-stage Docker build for?",
                (
                    "build tools in an earlier stage",
                    "copy only artefacts into the final stage",
                    "smaller runtime image",
                    "smaller attack surface",
                ),
                "A multi-stage build compiles or installs in a stage with the full "
                "toolchain, then copies only the built artefacts into a slim final image. "
                "The result is smaller and ships fewer tools an attacker could use.",
            ),
        ),
    ),
    BankTopic(
        "Git",
        ("git", "github", "gitlab"),
        (
            BankQuestion(
                "What is the difference between git merge and git rebase, and when "
                "should you avoid rebasing?",
                (
                    "merge creates a merge commit",
                    "rebase replays commits onto a new base",
                    "rebase rewrites history",
                    "never rebase shared branches",
                ),
                "merge joins two histories with a merge commit and keeps both as they "
                "were. rebase replays your commits on top of another branch, giving a "
                "linear history but new commit ids, so never rebase commits others have "
                "already pulled.",
            ),
            BankQuestion(
                "How do you undo a bad commit in Git, depending on whether it has been "
                "pushed?",
                (
                    "git revert adds an inverse commit",
                    "git reset moves the branch pointer",
                    "do not reset pushed commits",
                    "reflog recovers lost commits",
                ),
                "For a pushed commit, git revert adds a new commit that undoes it without "
                "rewriting history. For local work, git reset moves the branch back. If "
                "something is lost, git reflog still lists where the branch pointed.",
            ),
        ),
    ),
    # --- general topics: used to fill an interview when few skills match ---
    BankTopic(
        "System design",
        ("system design", "microservices", "distributed systems"),
        (
            BankQuestion(
                "Why would you move slow work behind a queue, and what has to be true of "
                "the worker for retries to be safe?",
                (
                    "respond immediately and process asynchronously",
                    "absorb load spikes",
                    "at-least-once delivery",
                    "idempotent workers",
                ),
                "A queue lets the API answer at once while workers do slow work at their "
                "own pace, absorbing spikes. Queues usually deliver at least once, so a "
                "job can run twice, and the worker must be idempotent for that to be "
                "safe.",
            ),
            BankQuestion(
                "How would you add caching to a read-heavy endpoint, and how do you keep "
                "the cache from serving stale data?",
                (
                    "cache-aside pattern",
                    "time-to-live expiry",
                    "invalidate on write",
                    "cache stampede protection",
                ),
                "Cache-aside: read the cache, fall back to the database and store the "
                "result. Bound staleness with a TTL and delete the key when the data "
                "changes. Guard hot keys against a stampede with a lock or early refresh.",
            ),
        ),
    ),
    BankTopic(
        "Data structures",
        ("data structures", "algorithms", "dsa", "leetcode"),
        (
            BankQuestion(
                "How does a hash map give average O(1) lookups, and when does it degrade?",
                (
                    "hash function maps keys to buckets",
                    "collisions handled by chaining or probing",
                    "resizing keeps the load factor low",
                    "worst case O(n) with many collisions",
                ),
                "A hash function maps each key to a bucket, so lookup goes straight to "
                "it. Collisions are handled by chaining or probing, and the table resizes "
                "to keep the load factor low. With many collisions a lookup degrades to "
                "O(n).",
            ),
            BankQuestion(
                "When would you choose a breadth-first search over a depth-first search?",
                (
                    "BFS uses a queue and DFS a stack",
                    "BFS finds shortest paths in unweighted graphs",
                    "DFS uses less memory on wide graphs",
                    "track visited nodes to avoid cycles",
                ),
                "BFS explores level by level with a queue, so it finds the shortest path "
                "in an unweighted graph. DFS goes deep with a stack or recursion and "
                "needs less memory on wide graphs. Both need a visited set to avoid "
                "cycles.",
            ),
        ),
    ),
    BankTopic(
        "HTTP",
        ("http", "rest", "restful", "rest api", "rest apis"),
        (
            BankQuestion(
                "What makes an HTTP method idempotent, and which methods are?",
                (
                    "repeating the request has the same effect",
                    "GET PUT and DELETE are idempotent",
                    "POST is not idempotent",
                    "idempotency keys make retries safe",
                ),
                "A method is idempotent if sending it twice has the same effect as once. "
                "GET, PUT and DELETE are; POST is not, which is why APIs accept an "
                "idempotency key so a retried POST does not create a duplicate.",
            ),
            BankQuestion(
                "What is the difference between authentication and authorization, and "
                "how do 401 and 403 map to them?",
                (
                    "authentication proves who you are",
                    "authorization decides what you may do",
                    "401 for missing or invalid credentials",
                    "403 for an authenticated user without permission",
                ),
                "Authentication establishes identity; authorization decides what that "
                "identity may do. A 401 means the credentials are missing or invalid; a "
                "403 means the user is known but not allowed.",
            ),
        ),
    ),
)

#: Used to fill an interview when the résumé matches fewer topics than needed.
_GENERAL = ("System design", "Data structures", "HTTP")
_BY_NAME = {topic.name: topic for topic in _TOPICS}


def _pattern(alias: str) -> re.Pattern[str]:
    # Whole words only: "java" must not match inside "javascript", nor "git"
    # inside "digital".
    return re.compile(rf"(?<![a-z0-9]){re.escape(alias)}(?![a-z0-9])")


_PATTERNS = [(topic, [_pattern(a) for a in topic.aliases]) for topic in _TOPICS]


@dataclass(frozen=True)
class KeywordSkill:
    name: str
    evidence_span: str


def find_skills(text: str) -> list[KeywordSkill]:
    """Bank topics the text mentions, in the order they first appear."""
    lowered = text.lower()
    found: list[tuple[int, KeywordSkill]] = []
    for topic, patterns in _PATTERNS:
        hits = [m for p in patterns if (m := p.search(lowered))]
        if hits:
            first = min(hits, key=lambda m: m.start())
            # The words as the résumé wrote them; lower() keeps offsets.
            span = text[first.start() : first.end()]
            found.append((first.start(), KeywordSkill(topic.name, span)))
    return [skill for _, skill in sorted(found, key=lambda pair: pair[0])]


def _round_robin(topics: list[tuple[str, BankTopic]]):
    """Each topic's first question, then each one's second, and so on."""
    for round_ in range(max((len(t.questions) for _, t in topics), default=0)):
        for label, topic in topics:
            if round_ < len(topic.questions):
                yield label, topic.questions[round_]


def pick_questions(
    skill_names: list[str], count: int = QUESTIONS_PER_INTERVIEW
) -> list[tuple[str, BankQuestion]]:
    """`count` (topic label, question) pairs, deterministic.

    The candidate's own skills come first, both questions each, then general
    topics fill whatever is left. A skill is labelled with the candidate's own
    name for it ("PostgreSQL", not the bank's "SQL"), so the skill map matches
    it to the résumé.
    """
    matched: dict[str, tuple[str, BankTopic]] = {}
    for name in skill_names:
        topic = bank_topic_for(name)
        if topic is not None and topic.name not in matched:
            matched[topic.name] = (name, topic)
    general = [(n, _BY_NAME[n]) for n in _GENERAL if n not in matched]

    picked: list[tuple[str, BankQuestion]] = []
    for pair in (*_round_robin(list(matched.values())), *_round_robin(general)):
        if len(picked) == count:
            break
        picked.append(pair)
    return picked


def bank_topic_for(name: str) -> BankTopic | None:
    """The bank topic a skill name belongs to, if any."""
    if name in _BY_NAME:
        return _BY_NAME[name]
    matches = find_skills(name)
    return _BY_NAME[matches[0].name] if matches else None
