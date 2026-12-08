"""Admin and evaluation commands that must not be reachable over HTTP.

    python -m app.cli create-recruiter alice@company.com
    python -m app.cli promote bob@company.com
    python -m app.cli eval-grading --runs 3
    python -m app.cli recalibrate
    python -m app.cli ingest-kb
    python -m app.cli label-grading
    python -m app.cli seed-demo [--reset]
    python -m app.cli export-overrides --out eval/golden/overrides.jsonl

In Docker: `docker compose exec api python -m app.cli create-recruiter ...`.

Recruiters can read every candidate's answers, so the role is granted by
someone with shell access to the server — never chosen on a sign-up form.
The password is prompted for (not passed as an argument, which would land in
shell history); set INTERVIEWIQ_PASSWORD to script it.

The eval commands touch no database and enqueue nothing. They grade a
hand-labelled golden set through the same code the pipeline uses, so a change
to scoring can be defended with a number instead of an impression.
"""

from __future__ import annotations

import argparse
import asyncio
import getpass
import os
import sys

from sqlalchemy.ext.asyncio import AsyncSession

from app.db.session import async_session_factory
from app.models.user import UserRole
from app.services.user_service import EmailAlreadyRegistered, UserService

# --- user administration ---------------------------------------------------


async def create_recruiter(db: AsyncSession, email: str, password: str) -> str:
    try:
        user = await UserService(db).register(email, password, role=UserRole.recruiter)
    except EmailAlreadyRegistered:
        return f"{email} already has an account — use `promote` instead."
    return f"Created recruiter {user.email}."


async def promote(db: AsyncSession, email: str) -> str:
    service = UserService(db)
    user = await service.get_by_email(email)
    if user is None:
        return f"No account for {email}."
    await service.set_role(user, UserRole.recruiter)
    return f"{user.email} is now a recruiter."


def _password() -> str:
    if from_env := os.environ.get("INTERVIEWIQ_PASSWORD"):
        return from_env
    first = getpass.getpass("Password (min 8 characters): ")
    if len(first) < 8 or first != getpass.getpass("Repeat password: "):
        sys.exit("Passwords must match and be at least 8 characters.")
    return first


async def _run_user_command(args: argparse.Namespace) -> str:
    async with async_session_factory() as db:
        if args.command == "create-recruiter":
            message = await create_recruiter(db, args.email, _password())
        else:
            message = await promote(db, args.email)
        await db.commit()
        return message


async def _seed_demo(args: argparse.Namespace) -> str:
    from app.services.demo import seed_demo

    async with async_session_factory() as db:
        wrote = await seed_demo(db, reset=args.reset)
        await db.commit()
    return "Seeded the demo accounts." if wrote else "The demo is already seeded."


async def overrides_as_golden(db: AsyncSession) -> list:
    """Recruiter overrides as golden-set candidates, for a person to vet.

    Each override is a human score on a real answer, the cheapest source of new
    labelled data there is. Labels snap to the golden set's 0/0.25/.../1 scale.
    """
    from sqlalchemy import select

    from app.eval.golden import GoldenItem
    from app.models import Answer, Evaluation, Question

    rows = (
        await db.execute(
            select(Evaluation, Question, Answer)
            .join(Answer, Evaluation.answer_id == Answer.id)
            .join(Question, Answer.question_id == Question.id)
            .where(Evaluation.overridden_by_id.is_not(None))
            .order_by(Evaluation.updated_at)
        )
    ).all()
    return [
        GoldenItem(
            id=f"ov-{ev.id.hex[:8]}",
            topic=q.topic.lower(),
            question=q.text,
            expected_concepts=q.expected_concepts,
            answer=a.text,
            label=round(ev.final_score * 4) / 4,
            labeled_by="human",
            note=ev.override_note or "recruiter override",
        )
        for ev, q, a in rows
        if q.expected_concepts
    ]


async def _export_overrides(args: argparse.Namespace) -> str:
    """Nothing is added to the golden set itself: read the file, keep what
    holds up, then append it."""
    import json
    from pathlib import Path

    async with async_session_factory() as db:
        items = await overrides_as_golden(db)
    out = Path(args.out)
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(
        "".join(json.dumps(i.model_dump(), ensure_ascii=False) + "\n" for i in items),
        encoding="utf-8",
    )
    return f"Wrote {len(items)} override(s) to {out}. Vet them before adding to the golden set."


# --- evaluation ------------------------------------------------------------


async def _eval_grading(args: argparse.Namespace) -> None:
    from app.embedders import get_embedder, resolved_embedding_provider
    from app.eval.golden import load_golden
    from app.eval.grading_eval import evaluate, write_baseline
    from app.providers import get_provider

    items = load_golden()
    embedder = get_embedder()
    provider = get_provider()

    sources_by_item = None
    if args.grounded:
        from app.db.session import async_session_factory
        from app.eval.grading_eval import sources_for_golden_items

        async with async_session_factory() as db:
            sources_by_item = await sources_for_golden_items(db, embedder, items)
        covered = sum(1 for v in sources_by_item.values() if v)
        print(f"Grounded: retrieved passages for {covered}/{len(items)} items")

    print(
        f"Grading {len(items)} golden items — llm={provider.name}, "
        f"embedder={embedder.name} ({resolved_embedding_provider()}), runs={args.runs}\n"
    )
    report, results = await evaluate(
        items,
        embedder=embedder,
        provider=provider,
        runs=args.runs,
        sources_by_item=sources_by_item,
        delay_seconds=args.delay,
    )
    print(report.table())

    if args.write:
        path = write_baseline(report, results, name=args.name, embedder=embedder)
        print(f"\nBaseline written to {path}")
    else:
        print("\n(--no-write: nothing saved)")


async def _recalibrate(args: argparse.Namespace) -> None:
    from app.core.config import settings
    from app.embedders import get_embedder
    from app.eval.golden import load_golden
    from app.eval.grading_eval import sweep_coverage_threshold
    from app.providers import get_provider

    candidates: list[float] = []
    value = args.min
    while value <= args.max + 1e-9:
        candidates.append(round(value, 4))
        value += args.step

    items = load_golden()
    embedder = get_embedder()
    print(
        f"Sweeping EVAL_COVERAGE_THRESHOLD over {len(candidates)} values "
        f"with embedder={embedder.name} (current setting: "
        f"{settings.EVAL_COVERAGE_THRESHOLD})\n"
    )
    rows = await sweep_coverage_threshold(
        items, embedder=embedder, provider=get_provider(), candidates=candidates
    )

    print(f"  {'threshold':>10}  {'mae':>7}  {'kappa':>7}  {'review':>7}")
    for threshold, report in rows:
        marker = " <- current" if abs(threshold - settings.EVAL_COVERAGE_THRESHOLD) < 1e-9 else ""
        print(
            f"  {threshold:>10.2f}  {report.mae:>7.3f}  {report.kappa:>7.3f}  "
            f"{report.review_rate:>6.1%}{marker}"
        )

    # Lowest error wins; kappa breaks a tie, because two thresholds can sit the
    # same distance from the labels while disagreeing on the pass/fail calls.
    best_threshold, best = min(rows, key=lambda row: (row[1].mae, -row[1].kappa))
    print(
        f"\nBest: EVAL_COVERAGE_THRESHOLD={best_threshold:.2f} "
        f"(mae {best.mae:.3f}, kappa {best.kappa:.3f})"
    )
    if abs(best_threshold - settings.EVAL_COVERAGE_THRESHOLD) > 1e-9:
        print(f"Set it in .env:  EVAL_COVERAGE_THRESHOLD={best_threshold:.2f}")
    else:
        print("The current setting is already the best of the candidates.")


async def _ingest_kb(args: argparse.Namespace) -> None:
    from pathlib import Path

    from app.db.session import async_session_factory
    from app.embedders import get_embedder
    from app.services.kb_ingest import MixedEmbeddingModels, ingest_kb

    embedder = get_embedder()
    async with async_session_factory() as db:
        try:
            report = await ingest_kb(
                db,
                embedder,
                kb_dir=Path(args.kb_dir) if args.kb_dir else None,
                force=args.force,
                max_tokens=args.max_tokens,
                overlap_tokens=args.overlap_tokens,
            )
        except MixedEmbeddingModels as exc:
            sys.exit(f"Refused: {exc}")
        # Commit once, at the end: a half-ingested knowledge base is worse than
        # an unchanged one, because retrieval would silently cover half a topic.
        await db.commit()

    print(report.table())


async def _check_rag(args: argparse.Namespace) -> None:
    from app.embedders import get_embedder
    from app.services.rag_check import RAGNotReady, check_rag

    embedder = get_embedder()
    async with async_session_factory() as db:
        try:
            report = await check_rag(db, embedder, query=args.query)
        except RAGNotReady as exc:
            sys.exit(f"RAG not ready: {exc}")
    print(f"RAG ready: {report.documents} documents, {report.chunks} embedded chunks")
    print(f"  model: {embedder.name}, dimensions: {embedder.dim}")
    print(f"  query: {args.query}")
    for hit in report.hits:
        print(f"  {hit.similarity:.3f}  {hit.heading_path}  [{hit.chunk_id}]")


async def _eval_retrieval(args: argparse.Namespace) -> None:
    from app.core.config import settings
    from app.db.session import async_session_factory
    from app.embedders import get_embedder
    from app.eval.golden import load_retrieval_golden, load_uncovered_queries
    from app.eval.retrieval_eval import (
        compare_modes,
        comparison_table,
        false_grounding_rate,
        passage_precision,
    )

    embedder = get_embedder()
    splits = ("tune", "test") if args.split == "both" else (args.split,)
    held_out = None

    async with async_session_factory() as db:
        for split in splits:
            items = load_retrieval_golden(split=None if split == "all" else split)
            uncovered = load_uncovered_queries(split=None if split == "all" else split)
            role = {
                "tune": "settings are fitted on these",
                "test": "held out, reported only",
                "all": "tune and test together",
            }[split]
            print(
                f"[{split}] {len(items)} queries ({role}), k={args.k}, "
                f"embedder={embedder.name}"
            )
            print()

            reports = await compare_modes(db, embedder, items, k=args.k)
            wrongly_grounded, total_uncovered = await false_grounding_rate(
                db, embedder, uncovered, k=args.k
            )
            unfiltered = await passage_precision(db, embedder, items, passage_min_similarity=0.0)
            filtered = await passage_precision(db, embedder, items)

            print(comparison_table(reports))
            print()
            print(
                f"  false grounding   {wrongly_grounded}/{total_uncovered} uncovered queries "
                f"returned passages at RAG_MIN_SIMILARITY={settings.RAG_MIN_SIMILARITY}"
            )
            print(
                f"  passage floor     at RAG_PASSAGE_MIN_SIMILARITY="
                f"{settings.RAG_PASSAGE_MIN_SIMILARITY} (k={settings.RAG_TOP_K}): "
                f"{filtered.relevant_kept}/{unfiltered.relevant_kept} relevant passages kept, "
                f"unlisted passages {unfiltered.other_kept} -> {filtered.other_kept}, "
                f"precision {unfiltered.precision:.3f} -> {filtered.precision:.3f}"
            )

            by_mode = {r.mode: r for r in reports}
            hybrid, vector, keyword = by_mode["hybrid"], by_mode["vector"], by_mode["keyword"]
            best_single = max(vector.recall_at_k, keyword.recall_at_k)
            print(
                f"  hybrid recall@{args.k} {hybrid.recall_at_k:.3f} vs best single "
                f"{best_single:.3f} ({hybrid.recall_at_k - best_single:+.3f})"
            )
            if hybrid.misses:
                print()
                print(f"  hybrid found nothing relevant for {len(hybrid.misses)}:")
                for miss in hybrid.misses:
                    print(f"    {miss}")
            print()
            if split in ("test", "all"):
                held_out = hybrid

    # A floor turns this from a report into a guard: CI fails rather than
    # letting a prompt or chunking change quietly degrade retrieval. It reads
    # the held-out half, because a number from the half the settings were
    # fitted on would pass a change that had merely overfitted it.
    if args.floor and held_out is not None and held_out.recall_at_k < args.floor:
        sys.exit(
            f"FAIL: hybrid recall@{args.k} {held_out.recall_at_k:.3f} on the "
            f"held-out queries is below the floor of {args.floor:.3f}."
        )


async def _kb_gaps(args: argparse.Namespace) -> None:
    """What the knowledge base was asked for and could not answer.

    The corpus was scoped narrowly on purpose and only improves if something
    says what to write next. Guessing produces a knowledge base shaped like its
    author's assumptions; this is shaped like what candidates were actually
    asked about.
    """
    from datetime import UTC, datetime, timedelta

    from sqlalchemy import func, select

    from app.db.session import async_session_factory
    from app.models import KBCoverageMiss

    since = datetime.now(UTC) - timedelta(days=args.days)
    async with async_session_factory() as db:
        rows = (
            await db.execute(
                select(
                    KBCoverageMiss.skill,
                    func.count(KBCoverageMiss.id),
                    func.max(KBCoverageMiss.created_at),
                )
                .where(KBCoverageMiss.created_at >= since)
                .group_by(KBCoverageMiss.skill)
                .order_by(func.count(KBCoverageMiss.id).desc())
                .limit(args.limit)
            )
        ).all()
        example = {
            skill: await db.scalar(
                select(KBCoverageMiss.query)
                .where(KBCoverageMiss.skill == skill)
                .order_by(KBCoverageMiss.created_at.desc())
                .limit(1)
            )
            for skill, _, _ in rows
        }

    if not rows:
        print(f"No coverage gaps recorded in the last {args.days} days.")
        print("Either the corpus covers what was asked, or no grounded")
        print("interviews have run — check RAG_ENABLED.")
        return

    print(f"Skills the knowledge base could not answer (last {args.days} days)\n")
    width = max(len(skill) for skill, _, _ in rows)
    print(f"  {'skill':<{width}}  {'misses':>6}  last seen")
    print(f"  {'-' * width}  {'-' * 6}  {'-' * 10}")
    for skill, count, last in rows:
        print(f"  {skill:<{width}}  {count:>6}  {last:%Y-%m-%d}")
    print("\nMost recent query per skill, so a near-miss can be reproduced:")
    for skill, _, _ in rows:
        print(f"  {skill}: {(example.get(skill) or '')[:90]}")
    print("\nWrite the top entries into backend/kb/, then: python -m app.cli ingest-kb")


_KEY_TO_SCORE = {"0": 0.0, "1": 0.25, "2": 0.5, "3": 0.75, "4": 1.0}


def _label_grading(args: argparse.Namespace) -> None:
    """Replace bootstrap labels with real ones, one keypress at a time.

    The bootstrap labels make the harness runnable today; they cannot make it
    *meaningful*, because a set labelled by the same family of model being
    measured only reports self-consistency. This is the tool that fixes that.
    """
    from app.eval.golden import load_golden, save_golden

    items = load_golden()
    todo = [i for i in items if args.all or i.labeled_by != "human"]
    if not todo:
        print("Every item already carries a human label. Use --all to revisit them.")
        return

    print(
        f"{len(todo)} item(s) to label.  "
        f"0=0.00  1=0.25  2=0.50  3=0.75  4=1.00  |  [s]kip  [q]uit and save\n"
        "Score how well the answer covers the expected concepts.\n"
    )

    changed = 0
    for n, item in enumerate(todo, start=1):
        concepts = "\n".join(f"      - {c}" for c in item.expected_concepts)
        print("=" * 78)
        print(f"[{n}/{len(todo)}]  {item.id}  ({item.topic})")
        print(f"\n  Q: {item.question}")
        print(f"\n  Expected concepts:\n{concepts}")
        print(f"\n  Answer:\n      {item.answer}")
        print(f"\n  current: {item.label:.2f} ({item.labeled_by}) — {item.note}")

        while True:
            try:
                choice = input("\n  score > ").strip().lower()
            except (EOFError, KeyboardInterrupt):
                choice = "q"
            if choice in _KEY_TO_SCORE:
                item.label = _KEY_TO_SCORE[choice]
                item.labeled_by = "human"
                changed += 1
                break
            if choice == "s":
                break
            if choice == "q":
                save_golden(items)
                print(f"\nSaved. {changed} item(s) relabelled.")
                return
            print("  Enter 0-4, or s to skip, or q to quit.")

    save_golden(items)
    print(f"\nDone. {changed} item(s) relabelled.")


# --- entry point -----------------------------------------------------------


def main() -> None:
    parser = argparse.ArgumentParser(prog="python -m app.cli")
    commands = parser.add_subparsers(dest="command", required=True)

    commands.add_parser("create-recruiter", help="new recruiter account").add_argument("email")
    commands.add_parser("promote", help="make an existing account a recruiter").add_argument(
        "email"
    )

    seed = commands.add_parser(
        "seed-demo", help="create the read-only demo candidate, recruiter and interviews"
    )
    seed.add_argument(
        "--reset", action="store_true", help="delete the demo accounts first and reseed"
    )

    export = commands.add_parser(
        "export-overrides", help="write recruiter overrides as golden-set candidates"
    )
    export.add_argument("--out", default="eval/golden/overrides.candidates.jsonl")

    run_eval = commands.add_parser("eval-grading", help="score the golden set, print metrics")
    run_eval.add_argument(
        "--runs", type=int, default=1, help="grade each item N times to measure stability"
    )
    run_eval.add_argument("--name", default="grading", help="baseline filename stem")
    run_eval.add_argument(
        "--delay",
        type=float,
        default=0.0,
        help="seconds between items; needed to stay inside free-tier rate limits",
    )
    run_eval.add_argument(
        "--grounded",
        action="store_true",
        help="give the judge retrieved reference passages (simulates grounded grading)",
    )
    run_eval.add_argument(
        "--no-write", dest="write", action="store_false", help="print only, save nothing"
    )

    recal = commands.add_parser(
        "recalibrate", help="sweep EVAL_COVERAGE_THRESHOLD against the golden set"
    )
    recal.add_argument("--min", type=float, default=0.20)
    recal.add_argument("--max", type=float, default=0.90)
    recal.add_argument("--step", type=float, default=0.05)

    ingest = commands.add_parser(
        "ingest-kb", help="build the knowledge base from backend/kb/"
    )
    ingest.add_argument(
        "--force",
        action="store_true",
        help="re-chunk and re-embed everything, including unchanged files",
    )
    ingest.add_argument("--kb-dir", default=None, help="override the source directory")
    ingest.add_argument("--max-tokens", type=int, default=400, help="target chunk size")
    ingest.add_argument("--overlap-tokens", type=int, default=50, help="chunk overlap")

    from app.services.rag_check import DEFAULT_QUERY

    rag_check = commands.add_parser(
        "check-rag", help="verify the RAG flag, KB compatibility, and live hybrid retrieval"
    )
    rag_check.add_argument("--query", default=DEFAULT_QUERY, help="a query covered by the KB")

    retrieval = commands.add_parser(
        "eval-retrieval", help="compare vector / keyword / hybrid on the golden set"
    )
    retrieval.add_argument("--k", type=int, default=5, help="how many passages to score")
    retrieval.add_argument(
        "--floor",
        type=float,
        default=0.0,
        help="exit non-zero if hybrid recall@k on the held-out split falls below this (for CI)",
    )
    retrieval.add_argument(
        "--split",
        choices=("both", "tune", "test", "all"),
        default="both",
        help="which half of the golden set to score; `both` reports tune and test separately",
    )

    gaps = commands.add_parser(
        "kb-gaps", help="skills the knowledge base could not answer"
    )
    gaps.add_argument("--days", type=int, default=30, help="look-back window")
    gaps.add_argument("--limit", type=int, default=20, help="how many skills to show")

    label = commands.add_parser("label-grading", help="hand-label the golden set")
    label.add_argument(
        "--all", action="store_true", help="revisit items that already have a human label"
    )

    args = parser.parse_args()

    match args.command:
        case "create-recruiter" | "promote":
            print(asyncio.run(_run_user_command(args)))
        case "export-overrides":
            print(asyncio.run(_export_overrides(args)))
        case "seed-demo":
            print(asyncio.run(_seed_demo(args)))
        case "eval-grading":
            asyncio.run(_eval_grading(args))
        case "recalibrate":
            asyncio.run(_recalibrate(args))
        case "ingest-kb":
            asyncio.run(_ingest_kb(args))
        case "check-rag":
            asyncio.run(_check_rag(args))
        case "eval-retrieval":
            asyncio.run(_eval_retrieval(args))
        case "kb-gaps":
            asyncio.run(_kb_gaps(args))
        case "label-grading":
            _label_grading(args)


if __name__ == "__main__":
    main()
