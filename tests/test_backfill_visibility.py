"""Transaction-visibility guarantees for whole-library backfill.

A suggestion produced while a backfill is in flight must reflect either the
pre-backfill library or the fully committed post-backfill library — never a
partial mix.  PostgreSQL READ COMMITTED snapshots plus a single batch
transaction provide this; the advisory lock additionally serializes planning.
"""
import os

os.environ.setdefault("DATABASE_URL", "postgresql://wangxu@127.0.0.1:18106/wangxu_test")
os.environ.setdefault("REDIS_URL", "redis://127.0.0.1:16379/0")
os.environ.setdefault("PROJECT_ID", "wangxu-test")
os.environ.setdefault("JWT_SECRET", "test-secret-key-at-least-32-characters-long-xx")
os.environ.setdefault("SEED_DEMO", "false")

import psycopg
from psycopg.rows import dict_row
import pytest

from core.config import DATABASE_URL
from core.db import transaction
from domain import precedents
from domain.precedents import PrecedentInput
from domain.terms import Chapter, Topic


@pytest.fixture(autouse=True)
def _clean():
    yield
    with transaction() as conn:
        conn.execute("TRUNCATE precedent_backfill_batches, approval_precedents "
                     "RESTART IDENTITY CASCADE")


def _conn():
    return psycopg.connect(DATABASE_URL, row_factory=dict_row)


def test_open_backfill_never_exposes_partial_library():
    # Two committed seed precedents.
    for i in (1, 2):
        with transaction() as conn:
            precedents.add_precedent(conn, PrecedentInput(
                code=f"V-{i}", topics={Topic.PREMISES},
                chapters={Chapter.REGISTRY, Chapter.OPERATIONS}))

    writer = _conn()
    try:
        with writer.transaction():
            writer.execute("SELECT pg_advisory_xact_lock(%s)", (precedents.LIBRARY_LOCK_KEY,))
            with writer.cursor() as cur:
                cur.executemany(
                    "INSERT INTO approval_precedents(code,identity,topics,chapters) "
                    "VALUES (%s,%s,%s,%s)",
                    [(f"V-N{j}", f"V-N{j}", ["premises"], ["registry"]) for j in range(1, 5)],
                )
            # Batch still uncommitted: another connection sees only the pre-state.
            with transaction() as reader:
                count = reader.execute("SELECT count(*) AS n FROM approval_precedents").fetchone()["n"]
                assert count == 2
                _, digest_during = precedents.snapshot(reader)
        # After commit, a fresh connection sees the whole post-backfill library.
        with transaction() as reader:
            count = reader.execute("SELECT count(*) AS n FROM approval_precedents").fetchone()["n"]
            assert count == 6
            _, digest_after = precedents.snapshot(reader)
            assert digest_after != digest_during
            # No partial codes ever became visible to another connection.
            partial = reader.execute(
                "SELECT count(*) AS n FROM approval_precedents WHERE code LIKE 'V-N%'").fetchone()["n"]
            assert partial == 4
    finally:
        writer.close()


def test_rolled_back_backfill_restores_pre_state_digest():
    with transaction() as conn:
        precedents.add_precedent(conn, PrecedentInput(
            code="R-1", topics={Topic.PREMISES}, chapters={Chapter.REGISTRY}))
        precedents.add_precedent(conn, PrecedentInput(
            code="R-2", topics={Topic.PREMISES, Topic.PEDESTRIAN},
            chapters={Chapter.REGISTRY}))
        _, pre_digest = precedents.snapshot(conn)

    writer = _conn()
    try:
        with pytest.raises(Exception):
            with writer.transaction():
                writer.execute("SELECT pg_advisory_xact_lock(%s)", (precedents.LIBRARY_LOCK_KEY,))
                with writer.cursor() as cur:
                    cur.executemany(
                        "INSERT INTO approval_precedents(code,identity,topics,chapters) "
                        "VALUES (%s,%s,%s,%s)",
                        [("R-3", "R-3", ["premises"], ["registry"]),
                         ("R-1", "R-1", ["premises"], ["registry"])],  # duplicate -> abort
                    )
    finally:
        writer.close()

    with transaction() as conn:
        assert conn.execute("SELECT count(*) AS n FROM approval_precedents").fetchone()["n"] == 2
        _, post_digest = precedents.snapshot(conn)
        assert post_digest == pre_digest
        assert conn.execute(
            "SELECT count(*) AS n FROM precedent_backfill_batches").fetchone()["n"] == 0
