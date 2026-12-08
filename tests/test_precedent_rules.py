"""Behavioural tests for renumbering, ratio planning, idempotency and backfill."""
import os
import time

import pytest

from core.db import transaction
from core.errors import DomainError
from domain import chapter_plans, editions, precedents
from domain.editions import EditionInput, NoticeInput
from domain.precedents import BackfillInput, PrecedentInput, RenumberInput
from domain.terms import Chapter, Topic

T = Topic
C = Chapter


def _topics(*names):
    return {T(name) for name in names}


def _chapters(*names):
    return {C(name) for name in names}


@pytest.fixture(autouse=True)
def _clean_business_tables():
    yield
    with transaction() as conn:
        conn.execute("TRUNCATE rehearsal_dispatches, stamp_impressions, chapter_plans, "
                     "notice_editions, notice_files, precedent_renumbers, "
                     "precedent_backfill_batches, approval_precedents RESTART IDENTITY CASCADE")


def _add(code, topics, chapters):
    with transaction() as conn:
        return precedents.add_precedent(
            conn, PrecedentInput(code=code, topics=_topics(*topics), chapters=_chapters(*chapters))
        )


def _notice_and_edition(prefix, topics, mandatory=()):
    with transaction() as conn:
        editions.file_notice(conn, NoticeInput(code=f"{prefix}-N", caption="Rehearsal notice caption"), "t_operator")
        edition = editions.append(
            conn, f"{prefix}-N",
            EditionInput(expected_previous=0, summary="Summary of the rehearsal notice content here.",
                         topics=_topics(*topics), mandatory_chapters=_chapters(*mandatory)),
            "t_operator",
        )
    return f"{prefix}-N", edition["edition"]


def _estimate(code, edition):
    with transaction() as conn:
        return chapter_plans.estimate(conn, code, edition)


# --- R1: renumbering must not change the re-issued suggestion ---------------

def test_renumber_keeps_digest_and_plan(seed_library):
    code, edition = _notice_and_edition("R1", ("premises", "pedestrian"))
    first = _estimate(code, edition)

    with transaction() as conn:
        conn.execute("SELECT pg_advisory_xact_lock(%s)", (precedents.LIBRARY_LOCK_KEY,))
        precedents.renumber(conn, "SW-01", RenumberInput(next_code="SW-2024-01"), "t_admin")

    # Record preserved under a new code with the same stable identity.
    with transaction() as conn:
        row = conn.execute("SELECT * FROM approval_precedents WHERE identity='SW-01'").fetchone()
        history = conn.execute(
            "SELECT * FROM precedent_renumbers WHERE identity='SW-01'").fetchall()
    assert row["code"] == "SW-2024-01"
    assert len(history) == 1 and history[0]["previous_code"] == "SW-01"

    second = _estimate(code, edition)
    assert second["id"] == first["id"]                       # no second version
    assert second["training_digest"] == first["training_digest"]
    assert second["required"] == first["required"]
    assert second["scores"] == first["scores"]


def test_renumber_retry_does_not_add_another_plan(seed_library):
    code, edition = _notice_and_edition("R1B", ("exhibit", "funding"))
    first = _estimate(code, edition)
    with transaction() as conn:
        conn.execute("SELECT pg_advisory_xact_lock(%s)", (precedents.LIBRARY_LOCK_KEY,))
        precedents.renumber(conn, "SW-06", RenumberInput(next_code="SW-2024-06"), "t_admin")
    _estimate(code, edition)
    _estimate(code, edition)
    with transaction() as conn:
        count = conn.execute(
            "SELECT count(*) AS n FROM chapter_plans WHERE notice_code=%s AND edition=%s",
            (code, edition)).fetchone()["n"]
    assert count == 1
    assert _estimate(code, edition)["id"] == first["id"]


def test_renumber_unknown_and_duplicate_rejected(seed_library):
    with transaction() as conn:
        conn.execute("SELECT pg_advisory_xact_lock(%s)", (precedents.LIBRARY_LOCK_KEY,))
        with pytest.raises(DomainError) as missing:
            precedents.renumber(conn, "NOPE", RenumberInput(next_code="SW-X"), "t_admin")
        assert missing.value.status == 404
        with pytest.raises(DomainError) as clash:
            precedents.renumber(conn, "SW-01", RenumberInput(next_code="SW-02"), "t_admin")
        assert clash.value.status == 409


# --- R2: whole-library same-topic ratio; accessibility not forced ------------

def _build_sixteen(prefix):
    """16 same-topic approvals; 11 carry accessibility, every one has registry."""
    for i in range(1, 17):
        accessible = i <= 11
        chapters = ["registry"] + (["accessibility"] if accessible else [])
        _add(f"{prefix}-P{i:02d}", ("premises", "pedestrian"), chapters)


def test_eleven_of_sixteen_accessibility_does_not_require_stamp():
    _build_sixteen("R2")
    code, edition = _notice_and_edition("R2", ("premises", "pedestrian"))
    plan = _estimate(code, edition)
    assert plan["same_topic_sample"] == 16
    assert plan["scores"]["accessibility"] == pytest.approx(11 / 16)
    assert "accessibility" not in plan["required"]
    assert "registry" in plan["required"]                    # ratio 1.0 -> required


def test_unanimous_chapter_is_required_and_explicit_always_wins():
    _build_sixteen("R2U")
    code, edition = _notice_and_edition("R2U", ("premises", "pedestrian"),
                                        mandatory=("accessibility",))
    plan = _estimate(code, edition)
    # Explicit mandatory chapter is required even though its library ratio is < 1.
    assert "accessibility" in plan["required"]
    assert "registry" in plan["required"]


def test_ratio_is_whole_library_same_topic_proportion():
    # 4 same-topic rows; operations appears in 3 -> 0.75 (not required);
    # archive appears in 4 -> 1.0 (required).
    _add("RT-1", ("premises",), ("registry", "operations", "archive"))
    _add("RT-2", ("premises", "pedestrian"), ("registry", "operations", "archive"))
    _add("RT-3", ("pedestrian",), ("registry", "operations", "archive"))
    _add("RT-4", ("premises", "access"), ("registry", "archive"))
    # A different-topic row must be excluded from the same-topic denominator.
    _add("RT-5", ("funding", "exhibit"), ("registry", "finance"))
    code, edition = _notice_and_edition("RT", ("premises", "pedestrian"))
    plan = _estimate(code, edition)
    assert plan["same_topic_sample"] == 4
    assert plan["scores"]["operations"] == pytest.approx(0.75)
    assert plan["scores"]["archive"] == pytest.approx(1.0)
    assert "operations" not in plan["required"]
    assert "archive" in plan["required"]
    assert "finance" not in plan["required"]


def test_need_two_same_topic_precedents():
    _add("ONE-1", ("funding",), ("registry", "finance"))
    code, edition = _notice_and_edition("ONE", ("funding",))
    with pytest.raises(DomainError) as exc:
        _estimate(code, edition)
    assert exc.value.status == 409


# --- R5: atomic backfill preserves the prior library on failure --------------

def test_backfill_is_atomic_and_recorded():
    _add("BF-1", ("premises",), ("registry", "operations"))
    _add("BF-2", ("premises", "pedestrian"), ("registry", "operations"))
    batch = [
        PrecedentInput(code=f"BF-N{i}", topics=_topics("premises"),
                       chapters=_chapters("registry")) for i in range(1, 4)
    ]
    with transaction() as conn:
        conn.execute("SELECT pg_advisory_xact_lock(%s)", (precedents.LIBRARY_LOCK_KEY,))
        result = precedents.backfill(conn, BackfillInput(precedents=batch), "t_admin")
    assert result["library_size"] == 5
    assert result["batch"]["added_count"] == 3
    with transaction() as conn:
        assert conn.execute("SELECT count(*) AS n FROM approval_precedents").fetchone()["n"] == 5
        assert conn.execute("SELECT count(*) AS n FROM precedent_backfill_batches").fetchone()["n"] == 1


def test_failed_backfill_keeps_original_library():
    _add("FB-1", ("premises",), ("registry", "operations"))
    _add("FB-2", ("premises", "pedestrian"), ("registry", "operations"))
    good = [PrecedentInput(code=f"FB-G{i}", topics=_topics("premises"),
                           chapters=_chapters("registry")) for i in range(1, 3)]
    duplicate = [PrecedentInput(code="FB-1", topics=_topics("premises"),
                                chapters=_chapters("registry"))]
    with transaction() as conn:
        conn.execute("SELECT pg_advisory_xact_lock(%s)", (precedents.LIBRARY_LOCK_KEY,))
        with pytest.raises(Exception):
            precedents.backfill(conn, BackfillInput(precedents=good + duplicate), "t_admin")
    with transaction() as conn:
        assert conn.execute("SELECT count(*) AS n FROM approval_precedents").fetchone()["n"] == 2
        assert conn.execute("SELECT count(*) AS n FROM precedent_backfill_batches").fetchone()["n"] == 0


def test_backfill_creates_new_whole_library_plan_not_mixed_state():
    _build_sixteen("BFPL")
    code, edition = _notice_and_edition("BFPL", ("premises", "pedestrian"))
    before = _estimate(code, edition)
    assert "accessibility" not in before["required"]

    # Backfill five more unanimous (accessibility-bearing) approvals -> 16/21.
    more = [PrecedentInput(code=f"BFPL-M{i}", topics=_topics("premises", "pedestrian"),
                           chapters=_chapters("registry", "accessibility")) for i in range(1, 6)]
    with transaction() as conn:
        conn.execute("SELECT pg_advisory_xact_lock(%s)", (precedents.LIBRARY_LOCK_KEY,))
        precedents.backfill(conn, BackfillInput(precedents=more), "t_admin")

    after = _estimate(code, edition)
    assert after["id"] != before["id"]                          # new whole-library result
    assert after["training_digest"] != before["training_digest"]
    assert after["same_topic_sample"] == 21
    assert after["scores"]["accessibility"] == pytest.approx(16 / 21)
    # Still below unanimity, so accessibility remains non-mandatory.
    assert "accessibility" not in after["required"]


# --- R5: old plan still seals as-is after the new library settles -------------

def test_old_plan_seals_unchanged_after_backfill(seed_library):
    from domain import dispatch, impressions
    from domain.impressions import StampInput
    from domain.dispatch import DispatchInput

    code, edition = _notice_and_edition("ENV", ("exhibit", "expiry"))
    old_plan = _estimate(code, edition)

    # Use the seeded dies (one active die per chapter) and impress them.
    with transaction() as conn:
        impressions.impress(conn, code, edition,
                            StampInput(chapter=C.REGISTRY, serial="DIE-SW-R", slip_ref="SLIP-R-1"),
                            "operator")
        impressions.impress(conn, code, edition,
                            StampInput(chapter=C.ARCHIVE, serial="DIE-SW-X", slip_ref="SLIP-X-1"),
                            "admin")

    # A backfill produces a newer plan for the same edition.
    extra = [PrecedentInput(code=f"ENV-E{i}", topics=_topics("exhibit", "expiry"),
                            chapters=_chapters("registry", "archive", "finance"))
             for i in range(1, 4)]
    with transaction() as conn:
        conn.execute("SELECT pg_advisory_xact_lock(%s)", (precedents.LIBRARY_LOCK_KEY,))
        precedents.backfill(conn, BackfillInput(precedents=extra), "t_admin")
    new_plan = _estimate(code, edition)
    assert new_plan["id"] > old_plan["id"]

    # The old plan still seals against its own required chapters.
    with transaction() as conn:
        receipt = dispatch.seal(
            conn, code,
            DispatchInput(edition=edition, plan_id=old_plan["id"], envelope_ref="ENV-SEAL-1"),
            "t_admin",
        )
    assert receipt["plan_id"] == old_plan["id"]
    assert {item["chapter"] for item in receipt["stamp_manifest"]} == {"registry", "archive"}


# --- R4: latency at 8000 precedents ------------------------------------------

def test_plan_latency_under_two_seconds_at_eight_thousand():
    # Deterministic synthetic library of 8000 precedents across all topics.
    rows = []
    topic_choices = [t.value for t in Topic]
    chapter_choices = [c.value for c in Chapter]
    for i in range(8000):
        topics = {topic_choices[i % len(topic_choices)],
                  topic_choices[(i * 3) % len(topic_choices)]}
        chapters = {Chapter.REGISTRY.value,
                    chapter_choices[i % len(chapter_choices)]}
        rows.append(PrecedentInput(code=f"HVY-{i:05d}", topics=topics, chapters=chapters))
    with transaction() as conn:
        conn.execute("SELECT pg_advisory_xact_lock(%s)", (precedents.LIBRARY_LOCK_KEY,))
        with conn.cursor() as cur:
            cur.executemany(
                "INSERT INTO approval_precedents(code,identity,topics,chapters) VALUES (%s,%s,%s,%s)",
                [(r.code, r.code, sorted(x.value for x in r.topics),
                  sorted(x.value for x in r.chapters)) for r in rows],
            )
    code, edition = _notice_and_edition("HVY", ("premises", "pedestrian"))
    start = time.perf_counter()
    plan = _estimate(code, edition)
    elapsed = time.perf_counter() - start
    assert plan["same_topic_sample"] >= 2
    assert elapsed < 2.0, f"plan took {elapsed:.3f}s"
