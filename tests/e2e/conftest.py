import math
import os
from typing import Generator

import pytest
import redis
from sqlalchemy import Connection, create_engine, text
from fastapi.testclient import TestClient

from app.utils.jwt_utils import create_jwt
from app.models.auth.auth_model import upsert_user
from app.models.rooms.rooms_model import insert_room, insert_user_room
from app.models.expenses.expenses_model import insert_expense, insert_spending_splits, upsert_room_balance_summary_delta
from app.models.members.members_model import get_members
from db.engine import db_conn
from db import redis_circuit
from db.redis_client import redis_conn
from main import app


class FakeRedis:
    """In-memory stand-in for redis.Redis — keeps e2e tests from needing a live Redis.

    Supports get/setex/delete (auth cache), xadd (events) and a MULTI pipeline of
    set(nx, ex)/incr/ttl (rate limiter). Key expiry follows `now`, which tests advance
    to move past a window. Set `fail = True` to make every call raise like an outage.
    """

    def __init__(self) -> None:
        self._store: dict[str, str] = {}
        self._expires_at: dict[str, float] = {}
        self.streams: dict[str, list[dict]] = {}
        self.now = 0.0
        self.fail = False

    def _check(self) -> None:
        if self.fail:
            raise redis.ConnectionError("FakeRedis is down")

    def _expire_stale(self, key: str) -> None:
        expires_at = self._expires_at.get(key)
        if expires_at is not None and expires_at <= self.now:
            self._store.pop(key, None)
            self._expires_at.pop(key, None)

    def get(self, key: str) -> str | None:
        self._check()
        self._expire_stale(key)
        return self._store.get(key)

    def setex(self, key: str, ttl: int, value: str) -> None:
        self._check()
        self._store[key] = value
        self._expires_at[key] = self.now + ttl

    def set(self, key: str, value, ex: int | None = None, nx: bool = False) -> bool | None:
        self._check()
        self._expire_stale(key)
        if nx and key in self._store:
            return None
        self._store[key] = str(value)
        if ex is not None:
            self._expires_at[key] = self.now + ex
        else:
            self._expires_at.pop(key, None)
        return True

    def incr(self, key: str) -> int:
        self._check()
        self._expire_stale(key)
        value = int(self._store.get(key, "0")) + 1
        self._store[key] = str(value)
        return value

    def ttl(self, key: str) -> int:
        self._check()
        self._expire_stale(key)
        if key not in self._store:
            return -2
        expires_at = self._expires_at.get(key)
        return -1 if expires_at is None else math.ceil(expires_at - self.now)

    def delete(self, *keys: str) -> None:
        self._check()
        for key in keys:
            self._store.pop(key, None)
            self._expires_at.pop(key, None)

    def xadd(self, stream: str, fields: dict) -> None:
        self._check()
        self.streams.setdefault(stream, []).append(fields)

    def pipeline(self, transaction: bool = True) -> "FakePipeline":
        return FakePipeline(self)


class FakePipeline:
    """Queues calls and runs them together on execute(), like a MULTI/EXEC pipeline."""

    def __init__(self, redis_client: FakeRedis) -> None:
        self._redis = redis_client
        self._calls: list = []

    def __getattr__(self, name: str):
        method = getattr(self._redis, name)

        def queue(*args, **kwargs):
            self._calls.append((method, args, kwargs))
            return self

        return queue

    def execute(self) -> list:
        self._redis._check()
        calls, self._calls = self._calls, []
        return [method(*args, **kwargs) for method, args, kwargs in calls]


@pytest.fixture(autouse=True)
def _reset_redis_circuit():
    # A test that simulates a Redis outage trips the module-global circuit breaker;
    # without this, the next 30 s of tests would skip Redis entirely.
    redis_circuit.reset()
    yield
    redis_circuit.reset()


def _get_test_db_url() -> str:
    return (
        f"postgresql://{os.environ['TEST_DB_USER']}:{os.environ['TEST_DB_PASSWORD']}"
        f"@{os.environ['TEST_DB_HOST']}:{os.environ['TEST_DB_PORT']}/{os.environ['TEST_DB_NAME']}"
    )


@pytest.fixture(scope="session")
def db_engine():
    required = ["TEST_DB_NAME", "TEST_DB_HOST", "TEST_DB_PORT", "TEST_DB_USER", "TEST_DB_PASSWORD"]
    missing = [k for k in required if k not in os.environ]
    if missing:
        raise RuntimeError(
            f"Missing test DB env vars: {', '.join(missing)}. "
            "Run `docker compose -f docker-compose.test.yml up -d` and "
            "`scripts/sync_test_schema.sh`, then set TEST_DB_* in .env."
        )
    engine = create_engine(_get_test_db_url())
    yield engine
    engine.dispose()


@pytest.fixture
def conn(db_engine) -> Generator[Connection, None, None]:
    """A connection wrapped in a transaction that is always rolled back —
    every test gets an isolated view of the schema with no manual cleanup."""
    connection = db_engine.connect()
    transaction = connection.begin()
    try:
        yield connection
    finally:
        transaction.rollback()
        connection.close()


@pytest.fixture
def fake_redis() -> FakeRedis:
    return FakeRedis()


@pytest.fixture
def test_client(conn, fake_redis) -> Generator[TestClient, None, None]:
    def _override_db_conn():
        yield conn

    def _override_redis_conn():
        yield fake_redis

    app.dependency_overrides[db_conn] = _override_db_conn
    app.dependency_overrides[redis_conn] = _override_redis_conn
    with TestClient(app) as client:
        yield client
    app.dependency_overrides.pop(db_conn, None)
    app.dependency_overrides.pop(redis_conn, None)


def auth_headers(user: dict) -> dict[str, str]:
    token = create_jwt(user)
    return {"Authorization": f"Bearer {token}"}


@pytest.fixture
def make_user(conn):
    def _make_user(email: str, name: str | None = "Test User", profile: str | None = None) -> dict:
        return upsert_user(conn, email=email, name=name, profile=profile)

    return _make_user


@pytest.fixture
def make_room(conn):
    def _make_room(admin_user: dict, name: str | None = None) -> dict:
        room = insert_room(conn, name)
        insert_user_room(conn, admin_user["id"], room["id"], role="Admin")
        return room

    return _make_room


@pytest.fixture
def add_member(conn):
    def _add_member(room_id: int, user: dict, role: str = "Member") -> None:
        insert_user_room(conn, user["id"], room_id, role=role)

    return _add_member


@pytest.fixture
def make_expense(conn):
    def _make_expense(room_id: int, user_email: str, money: float = 10.0, material: str = "test item") -> dict:
        user_id = conn.execute(
            text('SELECT id FROM "Users" WHERE email = :email'), {"email": user_email}
        ).scalar_one()
        expense = insert_expense(conn, room_id, user_id, user_email, material, money)

        participants = get_members(conn, room_id)
        amount_owed = round(money / len(participants), 2)
        splits = [
            {
                "user_id": p["user_id"],
                "amount_paid": money if p["user_id"] == user_id else 0,
                "amount_owed": amount_owed,
            }
            for p in participants
        ]
        insert_spending_splits(conn, expense["id"], splits)
        for s in splits:
            upsert_room_balance_summary_delta(conn, room_id, s["user_id"], s["amount_paid"] - s["amount_owed"])

        return expense

    return _make_expense
