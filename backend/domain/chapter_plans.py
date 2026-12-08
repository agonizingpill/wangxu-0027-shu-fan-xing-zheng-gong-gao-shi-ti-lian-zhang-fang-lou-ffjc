"""Persist route suggestions against the exact edition that was analyzed.

A plan is idempotent on the whole-library content digest plus its resulting
required chapters.  Renumbering precedents does not change that digest, so a
retry returns the same plan instead of inserting another version.
"""
from psycopg.types.json import Jsonb

from core.errors import DomainError
from core.jobs import enqueue
from domain.chain_model import infer
from domain.editions import working_edition
from domain.precedents import LIBRARY_LOCK_KEY, snapshot
from domain.terms import Chapter


def request_plan(conn, code, edition):
    working_edition(conn, code, edition)
    return enqueue(conn, "infer_chapters", {"code": code, "edition": edition})


def plan(conn, code, edition, plan_id):
    row = conn.execute(
        "SELECT * FROM chapter_plans WHERE notice_code=%s AND edition=%s AND id=%s",
        (code, edition, plan_id),
    ).fetchone()
    if row is None:
        raise DomainError(404, "Chapter plan not found for this notice edition")
    return row


def estimate(conn, code, edition):
    working_edition(conn, code, edition)
    # Serialize against backfills/renumbers so the plan reflects a whole,
    # never half-written, library state.
    conn.execute("SELECT pg_advisory_xact_lock(%s)", (LIBRARY_LOCK_KEY,))
    current = working_edition(conn, code, edition)
    rows, digest = snapshot(conn)
    ratios, neighbors, sample_size = infer(current["topics"], rows)

    # The registry and every explicitly named chapter are always required;
    # model-added chapters require the stamp in every same-topic approval.
    required = sorted({
        Chapter.REGISTRY.value,
        *current["mandatory_chapters"],
        *(chapter for chapter, ratio in ratios.items() if ratio == 1.0),
    })

    existing = conn.execute(
        "SELECT * FROM chapter_plans WHERE notice_code=%s AND edition=%s "
        "AND training_digest=%s ORDER BY id LIMIT 1",
        (code, edition, digest),
    ).fetchone()
    if existing is not None and set(existing["required"]) == set(required):
        return existing

    return conn.execute(
        "INSERT INTO chapter_plans "
        "(notice_code,edition,required,neighbors,training_digest,scores,same_topic_sample) "
        "VALUES (%s,%s,%s,%s,%s,%s,%s) RETURNING *",
        (code, edition, required, Jsonb(neighbors), digest, Jsonb(ratios), sample_size),
    ).fetchone()
