# Running the test suite

```bash
pytest -v              # everything
pytest tests/unit      # unit tests only — no database needed
pytest tests/e2e       # API tests
```

## Layout

- `tests/e2e/` — API tests through FastAPI's `TestClient`, one file per domain, against a real Postgres.
- `tests/unit/` — pure unit tests with external calls monkeypatched: `test_auth_providers.py` (Google token verification) and `test_push_service.py` (FCM send, dead-token pruning, never-raises).

The e2e tests run against a local, disposable Docker Postgres — never against the live
Supabase database in `.env`.

## One-time setup

```bash
./scripts/migrate_test_db.sh   # starts the container and applies db/migrations/*.sql via dbmate
```

Re-run `migrate_test_db.sh` any time a new migration is added to `db/migrations/` —
it starts the container if needed and runs `dbmate up`, which only applies
pending migrations. See `docs/MIGRATIONS.md` for how to write a new migration
and apply it across dev/test/(future) prod.

`TEST_DB_*` env vars in `.env` point at the container (`localhost:55432` by default).
`conftest.py` refuses to run if they're missing, so tests can never silently fall
back to a real database.

## Isolation

Each test gets its own connection wrapped in a transaction that is always rolled
back on teardown (`conn` fixture in `tests/e2e/conftest.py`). No test writes
persist — no manual cleanup needed, and tests can run in any order without
interfering with each other.

Two exceptions need two real concurrent transactions, so they commit on their own
connections and delete their user afterwards:
`test_replay_revokes_token_issued_by_concurrent_refresh` in `tests/e2e/test_auth.py`
and `test_link_cannot_miss_a_token_issued_by_concurrent_refresh` in
`tests/e2e/test_auth_link.py`.

## Redis

`test_client` overrides `redis_conn` with an in-memory `FakeRedis` (`tests/e2e/conftest.py`)
that supports `get` / `setex` / `delete` for the auth cache and `xadd` for events. No live
Redis is needed. Request the `fake_redis` fixture to assert on published events —
`fake_redis.streams["rg:emails"]` holds every entry published during the test.

## Push

`FIREBASE_CREDENTIALS_JSON` is not needed. e2e tests that cover push monkeypatch
`send_push`; `tests/unit/test_push_service.py` fakes the Firebase client.

## Fixtures

- `make_user(email, name=None, profile=None)` — upserts a `Users` row.
- `make_room(admin_user, name=None)` — creates a room with `admin_user` as Admin.
- `add_member(room_id, user, role="Member")` — adds a user to a room.
- `make_expense(room_id, user_email, money=10.0, material="test item")` — inserts an expense, splits it evenly across the room's current members, and updates their balances.
- `auth_headers(user)` — builds a Bearer token for a user dict (must include `id`, `email`). A plain function, imported from `conftest`, not a fixture.
- `fake_redis` — the in-memory Redis the app is using for this test. Advance `fake_redis.now` (seconds) to move past a rate-limit window; set `fake_redis.fail = True` to simulate an outage.

Local to `tests/e2e/test_auth.py`:

- `login(email=..., client=test_client)` — logs in through `POST /auth/login` with provider verification monkeypatched; returns the response body (both tokens and the user).
- `rollback_on_error_client` — a `TestClient` whose DB dependency rolls a failed request back to a savepoint, like the real `db_conn()`. The shared `test_client` never rolls anything back, so use this one when a test must prove that a write survives an error response.

Refresh-token tests move time by updating `used_at` / `expires_at` directly — the grace window and expiry are compared against the application clock, not Postgres `now()` (which is frozen for the length of the test's transaction).

## Notifications

`main.py` mounts only the push router (`POST` / `DELETE /api/v1/notifications/fcm-token`).
The room-scoped activity-log router (`/api/v1/rooms/{room_id}/notifications`) exists in
`app/api/notifications/` but is **not mounted**.

`tests/e2e/test_notifications.py` predates both facts: it targets the unmounted
activity-log routes and the removed `/push-subscriptions` routes, so it does not reflect
the running app. Rewriting it against the `fcm-token` endpoints is tracked in
`docs/TODOS.md`.
