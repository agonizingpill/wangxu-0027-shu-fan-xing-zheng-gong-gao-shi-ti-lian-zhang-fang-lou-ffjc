"""End-to-end HTTP + worker behaviour for the new precedent and planning rules."""
import os
import time

import pytest
from fastapi.testclient import TestClient

os.environ.setdefault("DATABASE_URL", "postgresql://wangxu@127.0.0.1:18106/wangxu_test")
os.environ.setdefault("REDIS_URL", "redis://127.0.0.1:16379/0")
os.environ.setdefault("PROJECT_ID", "wangxu-test")
os.environ.setdefault("JWT_SECRET", "test-secret-key-at-least-32-characters-long-xx")
os.environ.setdefault("SEED_DEMO", "false")

from main import app  # noqa: E402
from core.db import transaction  # noqa: E402
from domain.seed import seed as seed_business  # noqa: E402

client = TestClient(app)
BASE = ""


@pytest.fixture(autouse=True)
def _clean():
    with transaction() as conn:
        conn.execute("TRUNCATE rehearsal_dispatches, stamp_impressions, chapter_plans, "
                     "notice_editions, notice_files, precedent_renumbers, "
                     "precedent_backfill_batches, approval_precedents RESTART IDENTITY CASCADE")
    yield


def _token(role):
    resp = client.post("/auth/login", json={"username": role, "password": "pw12345678"})
    assert resp.status_code == 200, resp.text
    return {"Authorization": f"Bearer {resp.json()['access_token']}"}


def _wait_job(job_id):
    deadline = time.time() + 20
    while time.time() < deadline:
        resp = client.get(f"/jobs/{job_id}", headers=_token("viewer"))
        data = resp.json()
        if data["status"] in {"succeeded", "failed"}:
            return data
        time.sleep(0.1)
    raise AssertionError("job did not finish")


def _seed():
    with transaction() as conn:
        seed_business(conn)


def _notice_edition(code, topics, admin=False):
    auth = _token("operator")
    r = client.post("/notices", json={"code": code, "caption": "End to end rehearsal notice"},
                    headers=auth)
    assert r.status_code == 201, r.text
    r = client.post(f"/notices/{code}/editions",
                    json={"expected_previous": 0,
                          "summary": "A sufficiently long summary of the rehearsal notice text.",
                          "topics": topics, "mandatory_chapters": []}, headers=auth)
    assert r.status_code == 201, r.text
    return r.json()["edition"]


def test_full_flow_renumber_then_retry_returns_same_plan():
    _seed()
    admin = _token("admin")
    code = "E2E-1"
    edition = _notice_edition(code, ["premises", "pedestrian"])

    def start_plan():
        r = client.post(f"/notices/{code}/editions/{edition}/plans", headers=admin)
        assert r.status_code == 202, r.text
        return _wait_job(r.json()["job"]["id"])

    job1 = start_plan()
    assert job1["status"] == "succeeded"
    plan1 = job1["result"]

    # Renumber a same-topic precedent; the record persists with history.
    r = client.post("/precedents/SW-01/renumber", json={"next_code": "SW-2024-01"}, headers=admin)
    assert r.status_code == 200, r.text
    assert r.json()["code"] == "SW-2024-01"

    # Re-running the plan after renumber returns the same plan id (no new version).
    job2 = start_plan()
    assert job2["status"] == "succeeded"
    plan2 = job2["result"]
    assert plan2["id"] == plan1["id"]
    assert plan2["training_digest"] == plan1["training_digest"]

    detail = client.get(f"/notices/{code}/editions/{edition}/plans/{plan1['id']}",
                        headers=_token("viewer"))
    assert detail.status_code == 200
    assert detail.json()["same_topic_sample"] == plan1["same_topic_sample"]


def test_sixteen_precedents_ratio_excludes_accessibility():
    admin = _token("admin")
    for i in range(1, 17):
        chapters = ["registry"] + (["accessibility"] if i <= 11 else [])
        r = client.post("/precedents",
                        json={"code": f"E2E-P{i:02d}", "topics": ["premises", "pedestrian"],
                              "chapters": chapters}, headers=admin)
        assert r.status_code == 201, r.text
    code = "E2E-2"
    edition = _notice_edition(code, ["premises", "pedestrian"])
    r = client.post(f"/notices/{code}/editions/{edition}/plans", headers=admin)
    job = _wait_job(r.json()["job"]["id"])
    assert job["status"] == "succeeded", job
    plan = job["result"]
    assert plan["same_topic_sample"] == 16
    assert abs(plan["scores"]["accessibility"] - 11 / 16) < 1e-9
    assert "accessibility" not in plan["required"]
    assert "registry" in plan["required"]


def test_backfill_failure_preserves_library_and_success_is_atomic():
    admin = _token("admin")
    for i in range(1, 3):
        client.post("/precedents",
                    json={"code": f"E2E-B{i}", "topics": ["premises"],
                          "chapters": ["registry", "operations"]}, headers=admin)
    # A batch containing a duplicate code must fail wholly.
    bad = [{"code": f"E2E-N{i}", "topics": ["premises"], "chapters": ["registry"]} for i in range(1, 3)]
    bad.append({"code": "E2E-B1", "topics": ["premises"], "chapters": ["registry"]})
    r = client.post("/precedents/backfill", json={"precedents": bad}, headers=admin)
    assert r.status_code == 409
    with transaction() as conn:
        assert conn.execute("SELECT count(*) AS n FROM approval_precedents").fetchone()["n"] == 2
        assert conn.execute("SELECT count(*) AS n FROM precedent_backfill_batches").fetchone()["n"] == 0

    good = [{"code": f"E2E-N{i}", "topics": ["premises"], "chapters": ["registry"]} for i in range(1, 4)]
    r = client.post("/precedents/backfill", json={"precedents": good}, headers=admin)
    assert r.status_code == 201, r.text
    assert r.json()["library_size"] == 5
    with transaction() as conn:
        assert conn.execute("SELECT count(*) AS n FROM approval_precedents").fetchone()["n"] == 5


def test_viewer_cannot_mutate_library():
    viewer = _token("viewer")
    r = client.post("/precedents",
                    json={"code": "X-1", "topics": ["premises"], "chapters": ["registry"]},
                    headers=viewer)
    assert r.status_code == 403
    r = client.post("/precedents/backfill",
                    json={"precedents": [{"code": "X-2", "topics": ["premises"],
                                          "chapters": ["registry"]}]}, headers=viewer)
    assert r.status_code == 403


def test_old_plan_seals_after_backfill_creates_newer_plan():
    _seed()
    admin = _token("operator")
    code = "E2E-3"
    edition = _notice_edition(code, ["exhibit", "expiry"])
    r = client.post(f"/notices/{code}/editions/{edition}/plans", headers=admin)
    old_plan = _wait_job(r.json()["job"]["id"])["result"]

    # Impress the registry + archive stamps the old plan requires.
    op = _token("operator")
    r = client.post(f"/notices/{code}/editions/{edition}/impressions",
                    json={"chapter": "registry", "serial": "DIE-SW-R", "slip_ref": "E2E-SLIP-R"},
                    headers=op)
    assert r.status_code == 201, r.text
    ad = _token("admin")
    r = client.post(f"/notices/{code}/editions/{edition}/impressions",
                    json={"chapter": "archive", "serial": "DIE-SW-X", "slip_ref": "E2E-SLIP-X"},
                    headers=ad)
    assert r.status_code == 201, r.text

    # Backfill changes the library and yields a newer plan for the same edition.
    extra = [{"code": f"E2E-E{i}", "topics": ["exhibit", "expiry"],
              "chapters": ["registry", "archive", "finance"]} for i in range(1, 4)]
    r = client.post("/precedents/backfill", json={"precedents": extra}, headers=ad)
    assert r.status_code == 201, r.text
    r = client.post(f"/notices/{code}/editions/{edition}/plans", headers=admin)
    new_plan = _wait_job(r.json()["job"]["id"])["result"]
    assert new_plan["id"] > old_plan["id"]

    # The old plan still seals as-is (no "newer plan" rejection).
    r = client.post(f"/notices/{code}/rehearsal",
                    json={"edition": edition, "plan_id": old_plan["id"],
                          "envelope_ref": "E2E-ENVELOPE-1"}, headers=ad)
    assert r.status_code == 201, r.text
    assert r.json()["plan_id"] == old_plan["id"]
