"""Approval precedent library with stable identity and whole-library backfill.

A precedent's display ``code`` is the year-based archive number and may be
renumbered.  The logical record keeps an immutable ``identity`` so a renumber
never loses the record, and the change is appended to ``precedent_renumbers``.

The training digest is computed from topic/chapter content only (no code), so
renumbering an approval leaves the digest — and therefore a re-issued chapter
suggestion — unchanged.

Every mutating entry point (``add_precedent``, ``renumber``, ``backfill``) and
every plan estimation must run inside a transaction holding
``pg_advisory_xact_lock(LIBRARY_LOCK_KEY)``; the HTTP routes take that lock so
a suggestion can never read a half-written library.
"""
from hashlib import sha256
import json

from pydantic import BaseModel, Field

from core.errors import DomainError
from domain.terms import Chapter, Reference, Topic

# Serializes every operation that mutates or reads the whole precedent library,
# so a plan can never observe a half-written backfill.
LIBRARY_LOCK_KEY = 884302


class PrecedentInput(BaseModel):
    code: Reference
    topics: set[Topic] = Field(min_length=1)
    chapters: set[Chapter] = Field(min_length=1)


class RenumberInput(BaseModel):
    next_code: Reference


class BackfillInput(BaseModel):
    precedents: list[PrecedentInput] = Field(min_length=1)


def _content(topics, chapters):
    """Order-independent content fingerprint of a single precedent."""
    return [sorted(topics), sorted(chapters)]


def add_precedent(conn, body):
    topics = sorted(item.value for item in body.topics)
    chapters = sorted(item.value for item in body.chapters)
    return conn.execute(
        "INSERT INTO approval_precedents (code,identity,topics,chapters) "
        "VALUES (%s,%s,%s,%s) RETURNING *",
        (body.code, body.code, topics, chapters),
    ).fetchone()


def snapshot(conn):
    """Return all precedents and a code-independent content digest.

    Rows are ordered by their content (never by ``code``), so renumbering an
    approval does not alter the digest or the neighbor ordering.
    """
    rows = conn.execute(
        "SELECT identity, code, topics, chapters FROM approval_precedents"
    ).fetchall()
    payload = sorted(
        (row["identity"], _content(row["topics"], row["chapters"])) for row in rows
    )
    digest = sha256(json.dumps(payload, sort_keys=True).encode()).hexdigest()
    return rows, digest


def renumber(conn, code, body, actor):
    record = conn.execute(
        "SELECT * FROM approval_precedents WHERE code=%s FOR UPDATE", (code,)
    ).fetchone()
    if record is None:
        raise DomainError(404, "Approval precedent not found")
    if body.next_code == code:
        raise DomainError(409, "Next archive code is identical to the current code")
    clash = conn.execute(
        "SELECT 1 FROM approval_precedents WHERE code=%s", (body.next_code,)
    ).fetchone()
    if clash is not None:
        raise DomainError(409, "Archive code already assigned to another precedent")
    conn.execute(
        "UPDATE approval_precedents SET code=%s WHERE identity=%s",
        (body.next_code, record["identity"]),
    )
    conn.execute(
        "INSERT INTO precedent_renumbers (identity,previous_code,next_code,changed_by) "
        "VALUES (%s,%s,%s,%s)",
        (record["identity"], code, body.next_code, actor),
    )
    return conn.execute(
        "SELECT * FROM approval_precedents WHERE identity=%s", (record["identity"],)
    ).fetchone()


def backfill(conn, body, actor):
    """Insert a batch of precedents atomically.

    Any failure rolls the whole batch back, leaving the prior library intact.
    The prior and resulting whole-library digests are recorded for audit.
    """
    _, prior_digest = snapshot(conn)
    values = [
        (item.code, item.code,
         sorted(topic.value for topic in item.topics),
         sorted(chapter.value for chapter in item.chapters))
        for item in body.precedents
    ]
    with conn.cursor() as cursor:
        cursor.executemany(
            "INSERT INTO approval_precedents (code,identity,topics,chapters) "
            "VALUES (%s,%s,%s,%s)",
            values,
        )
    rows, resulting_digest = snapshot(conn)
    batch = conn.execute(
        "INSERT INTO precedent_backfill_batches "
        "(added_count,prior_digest,resulting_digest,filed_by) "
        "VALUES (%s,%s,%s,%s) RETURNING *",
        (len(values), prior_digest, resulting_digest, actor),
    ).fetchone()
    return {"batch": batch, "library_size": len(rows),
            "prior_digest": prior_digest, "resulting_digest": resulting_digest}
