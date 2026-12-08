"""Shared fixtures: migrated test database, role users and domain helpers."""
import os

os.environ.setdefault("DATABASE_URL", "postgresql://wangxu@127.0.0.1:18106/wangxu_test")
os.environ.setdefault("REDIS_URL", "redis://127.0.0.1:16379/0")
os.environ.setdefault("PROJECT_ID", "wangxu-test")
os.environ.setdefault("JWT_SECRET", "test-secret-key-at-least-32-characters-long-xx")
os.environ.setdefault("SEED_DEMO", "false")

import pytest

from core.bootstrap import migrate
from core.db import transaction
from core.passwords import encode_password
from domain.seed import seed as seed_business


@pytest.fixture(scope="session", autouse=True)
def _database():
    migrate()
    with transaction() as conn:
        for role in ("admin", "operator", "viewer"):
            conn.execute(
                "INSERT INTO users(username,password,role) VALUES (%s,%s,%s) ON CONFLICT DO NOTHING",
                (f"t_{role}", encode_password("pw12345678"), role),
            )
            conn.execute(
                "INSERT INTO users(username,password,role) VALUES (%s,%s,%s) ON CONFLICT DO NOTHING",
                (role, encode_password("pw12345678"), role),
            )
    yield


@pytest.fixture
def seed_library():
    """The eight standard historical precedents and five stamp dies."""
    with transaction() as conn:
        seed_business(conn)
    yield


def make_user(role):
    username = f"u_{role}_{os.urandom(4).hex()}"
    with transaction() as conn:
        conn.execute(
            "INSERT INTO users(username,password,role) VALUES (%s,%s,%s)",
            (username, encode_password("pw12345678"), role),
        )
    return username
