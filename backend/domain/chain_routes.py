"""Expose precedent ingestion, renumbering, atomic backfill and edition plans."""
from fastapi import APIRouter, Depends

from core.access import allow
from core.db import transaction
from domain.chapter_plans import plan, request_plan
from domain.precedents import (
    LIBRARY_LOCK_KEY,
    BackfillInput,
    PrecedentInput,
    RenumberInput,
    add_precedent,
    backfill,
    renumber,
)

router = APIRouter(tags=["Chapter routing"])


@router.post("/precedents", status_code=201)
def precedent(body: PrecedentInput, actor=Depends(allow("admin"))):
    with transaction() as conn:
        conn.execute("SELECT pg_advisory_xact_lock(%s)", (LIBRARY_LOCK_KEY,))
        return add_precedent(conn, body)


@router.post("/precedents/{code}/renumber", status_code=200)
def renumber_precedent(code: str, body: RenumberInput, actor=Depends(allow("admin"))):
    with transaction() as conn:
        conn.execute("SELECT pg_advisory_xact_lock(%s)", (LIBRARY_LOCK_KEY,))
        return renumber(conn, code, body, actor["username"])


@router.post("/precedents/backfill", status_code=201)
def backfill_precedents(body: BackfillInput, actor=Depends(allow("admin"))):
    with transaction() as conn:
        conn.execute("SELECT pg_advisory_xact_lock(%s)", (LIBRARY_LOCK_KEY,))
        return backfill(conn, body, actor["username"])


@router.post("/notices/{code}/editions/{edition}/plans", status_code=202)
def start(code: str, edition: int, _actor=Depends(allow("admin", "operator"))):
    with transaction() as conn:
        return {"job": request_plan(conn, code, edition)}


@router.get("/notices/{code}/editions/{edition}/plans/{plan_id}")
def details(code: str, edition: int, plan_id: int, _actor=Depends(allow())):
    with transaction() as conn:
        return plan(conn, code, edition, plan_id)
