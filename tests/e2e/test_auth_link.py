import json

import pytest
from sqlalchemy import text

from app.services.auth import auth_services
from tests.e2e.conftest import auth_headers

GUEST_URL = "/api/v1/auth/guest"
LINK_URL = "/api/v1/auth/link"
LOGIN_URL = "/api/v1/auth/login"
REFRESH_URL = "/api/v1/auth/refresh"

PROVIDER_PHOTO = "https://lh3.googleusercontent.com/photo.jpg"


def _bearer(body: dict) -> dict[str, str]:
    return {"Authorization": f"Bearer {body['access_token']}"}


@pytest.fixture
def provider(monkeypatch):
    """Makes provider verification return `email` for any token."""

    def _as(email: str, name: str = "Provider Name", picture: str | None = PROVIDER_PHOTO) -> None:
        monkeypatch.setattr(
            auth_services,
            "verify_provider_token",
            lambda provider, token: {"email": email, "name": name, "picture": picture},
        )

    return _as


@pytest.fixture
def guest(test_client):
    """Signs up a guest who has created a room and paid one expense in it."""

    def _guest(name: str = "Ravi") -> dict:
        body = test_client.post(GUEST_URL, json={"name": name}).json()
        room = test_client.post("/api/v1/rooms", json={"name": "Flat 4B"}, headers=_bearer(body)).json()
        expense = test_client.post(
            f"/api/v1/rooms/{room['id']}/expenses",
            json={"material": "milk", "money": 40.0},
            headers=_bearer(body),
        ).json()
        return {**body, "room": room, "expense": expense}

    return _guest


def _link(test_client, body: dict):
    return test_client.post(LINK_URL, json={"provider": "google", "token": "valid"}, headers=_bearer(body))


def _user_row(conn, user_id: int):
    return conn.execute(
        text('SELECT id, email, name, profile, type FROM "Users" WHERE id = :id'), {"id": user_id}
    ).fetchone()


class TestLinkUpgrade:
    def test_upgrades_guest_in_place(self, test_client, conn, provider, guest, fake_redis):
        g = guest()
        guest_id = g["user"]["id"]
        provider("ravi@example.com")

        r = _link(test_client, g)

        assert r.status_code == 200
        body = r.json()
        assert body["outcome"] == "upgraded"
        assert body["access_token"] and body["refresh_token"]
        # Same user: id kept, guest's own name kept, empty avatar filled from the provider.
        assert body["user"] == {
            "id": guest_id,
            "email": "ravi@example.com",
            "name": "Ravi",
            "profile": PROVIDER_PHOTO,
            "type": "registered",
        }
        row = _user_row(conn, guest_id)
        assert (row.email, row.type) == ("ravi@example.com", "registered")

        # The legacy payer email is backfilled on the guest's expenses.
        payer_email = conn.execute(
            text('SELECT "user" FROM "Spendings" WHERE id = :id'), {"id": g["expense"]["id"]}
        ).scalar_one()
        assert payer_email == "ravi@example.com"

        # Rooms and data are untouched and reachable with the new token.
        r = test_client.get(f"/api/v1/rooms/{g['room']['id']}/expenses", headers=_bearer(body))
        assert r.status_code == 200
        me = test_client.get("/api/v1/users/me", headers=_bearer(body)).json()
        assert me["type"] == "registered"

        entries = fake_redis.streams["rg:emails"]
        assert any(e["type"] == "welcome" and json.loads(e["payload"])["email"] == "ravi@example.com" for e in entries)

    def test_keeps_an_uploaded_avatar(self, test_client, conn, provider, guest):
        g = guest()
        conn.execute(
            text('UPDATE "Users" SET profile = :p WHERE id = :id'),
            {"p": "https://avatars.example.com/avatars/1/a.jpg", "id": g["user"]["id"]},
        )
        provider("ravi@example.com")

        body = _link(test_client, g).json()

        assert body["user"]["profile"] == "https://avatars.example.com/avatars/1/a.jpg"

    def test_ends_the_guest_session_and_starts_a_new_one(self, test_client, provider, guest):
        g = guest()
        provider("ravi@example.com")

        body = _link(test_client, g).json()

        assert test_client.post(REFRESH_URL, json={"refresh_token": g["refresh_token"]}).status_code == 401
        assert test_client.post(REFRESH_URL, json={"refresh_token": body["refresh_token"]}).status_code == 200

    def test_later_login_with_that_email_returns_the_same_user(self, test_client, provider, guest):
        g = guest()
        provider("ravi@example.com")
        _link(test_client, g)

        r = test_client.post(LOGIN_URL, json={"provider": "google", "token": "valid"})

        assert r.status_code == 200
        assert r.json()["user"]["id"] == g["user"]["id"]

    def test_linking_twice_is_forbidden(self, test_client, provider, guest):
        g = guest()
        provider("ravi@example.com")
        body = _link(test_client, g).json()

        r = _link(test_client, body)

        assert r.status_code == 403


class TestLinkMerge:
    def test_merges_guest_into_existing_account(self, test_client, conn, provider, guest, make_user, make_room):
        existing = make_user("ravi@example.com", name="Ravi K")
        own_room = make_room(existing, name="Office")
        g = guest()
        guest_id, room_id = g["user"]["id"], g["room"]["id"]
        conn.execute(
            text("INSERT INTO fcm_tokens (user_id, fcm_token) VALUES (:u, 'device-token')"), {"u": guest_id}
        )
        invite_id = conn.execute(
            text('INSERT INTO "Invite" (room, invited_by) VALUES (:r, :u) RETURNING id'), {"r": room_id, "u": guest_id}
        ).scalar_one()
        notification_id = conn.execute(
            text("""
                INSERT INTO notifications (room_id, triggered_by, activity_type, title, message)
                VALUES (:r, :u, 'expense', 't', 'm') RETURNING id
            """),
            {"r": room_id, "u": guest_id},
        ).scalar_one()
        provider("ravi@example.com")

        r = _link(test_client, g)

        assert r.status_code == 200
        body = r.json()
        assert body["outcome"] == "merged"
        assert body["user"]["id"] == existing["id"]
        assert body["user"]["name"] == "Ravi K"
        assert body["user"]["type"] == "registered"
        assert _user_row(conn, guest_id) is None

        uid = existing["id"]
        role = conn.execute(
            text('SELECT role FROM "UserRooms" WHERE user_id = :u AND room_id = :r'), {"u": uid, "r": room_id}
        ).scalar_one()
        assert role == "Admin"
        spending = conn.execute(
            text('SELECT user_id, "user" FROM "Spendings" WHERE id = :id'), {"id": g["expense"]["id"]}
        ).fetchone()
        assert (spending.user_id, spending.user) == (uid, "ravi@example.com")
        assert conn.execute(
            text('SELECT user_id FROM "SpendingSplits" WHERE spending_id = :id'), {"id": g["expense"]["id"]}
        ).scalar_one() == uid
        assert conn.execute(
            text('SELECT user_id FROM "RoomBalanceSummary" WHERE room_id = :r'), {"r": room_id}
        ).scalar_one() == uid
        assert conn.execute(text("SELECT user_id FROM fcm_tokens WHERE fcm_token = 'device-token'")).scalar_one() == uid
        assert conn.execute(text('SELECT invited_by FROM "Invite" WHERE id = :id'), {"id": invite_id}).scalar_one() == uid
        assert conn.execute(
            text("SELECT triggered_by FROM notifications WHERE id = :id"), {"id": notification_id}
        ).scalar_one() == uid

        # The account now sees both rooms.
        rooms = test_client.get("/api/v1/rooms", headers=_bearer(body)).json()
        assert {room["id"] for room in rooms} >= {room_id, own_room["id"]}

    def test_guest_credentials_stop_working(self, test_client, provider, guest, make_user):
        make_user("ravi@example.com")
        g = guest()
        provider("ravi@example.com")

        assert _link(test_client, g).status_code == 200

        assert test_client.get("/api/v1/users/me", headers=_bearer(g)).status_code == 401
        assert test_client.post(REFRESH_URL, json={"refresh_token": g["refresh_token"]}).status_code == 401

    def test_existing_sessions_of_the_account_survive(self, test_client, provider, guest, make_user):
        provider("ravi@example.com")
        other_device = test_client.post(LOGIN_URL, json={"provider": "google", "token": "valid"}).json()
        g = guest()

        assert _link(test_client, g).status_code == 200

        r = test_client.post(REFRESH_URL, json={"refresh_token": other_device["refresh_token"]})
        assert r.status_code == 200

    def test_shared_room_is_a_conflict_and_changes_nothing(
        self, test_client, conn, provider, guest, make_user, add_member
    ):
        existing = make_user("ravi@example.com")
        g = guest()
        add_member(g["room"]["id"], existing)
        provider("ravi@example.com")

        r = _link(test_client, g)

        assert r.status_code == 409
        assert str(g["room"]["id"]) in r.json()["detail"]
        row = _user_row(conn, g["user"]["id"])
        assert (row.type, row.email) == ("guest", None)
        assert test_client.post(REFRESH_URL, json={"refresh_token": g["refresh_token"]}).status_code == 200

    def test_account_created_after_lookup_falls_back_to_merge(
        self, test_client, conn, provider, guest, make_user, monkeypatch
    ):
        """A concurrent /auth/login creates the account between the email lookup and the
        upgrade: the upgrade's unique violation is caught and the guest is merged."""
        existing = make_user("ravi@example.com")
        g = guest()
        provider("ravi@example.com")
        real_lookup = auth_services.get_user_id_by_email
        calls = []

        def _stale_first_lookup(conn, email):
            calls.append(email)
            return None if len(calls) == 1 else real_lookup(conn, email)

        monkeypatch.setattr(auth_services, "get_user_id_by_email", _stale_first_lookup)

        r = _link(test_client, g)

        assert r.status_code == 200
        assert r.json()["outcome"] == "merged"
        assert r.json()["user"]["id"] == existing["id"]
        assert _user_row(conn, g["user"]["id"]) is None


class TestLinkAccess:
    def test_registered_user_is_forbidden(self, test_client, provider, make_user):
        user = make_user("someone@example.com")
        provider("other@example.com")

        r = test_client.post(LINK_URL, json={"provider": "google", "token": "valid"}, headers=auth_headers(user))

        assert r.status_code == 403

    def test_requires_authentication(self, test_client):
        r = test_client.post(LINK_URL, json={"provider": "google", "token": "valid"})
        assert r.status_code in (401, 403)

    def test_unknown_provider_leaves_guest_unchanged(self, test_client, conn, guest):
        g = guest()

        r = test_client.post(LINK_URL, json={"provider": "twitter", "token": "x"}, headers=_bearer(g))

        assert r.status_code == 400
        assert _user_row(conn, g["user"]["id"]).type == "guest"


def test_link_cannot_miss_a_token_issued_by_concurrent_refresh(db_engine, monkeypatch):
    """A refresh paused between reading its token and inserting the next one, raced by
    a link. The link must wait for it (family lock) and then revoke the token it issued;
    taking the user's row lock first would deadlock against the refresh's FK insert.
    Needs two real transactions, so it commits and deletes its own user afterwards."""
    import threading
    import uuid
    from datetime import datetime, timezone

    from app.models.auth.auth_model import insert_guest_user
    from tests.e2e.conftest import FakeRedis

    with db_engine.begin() as setup:
        guest = insert_guest_user(setup, "Race Guest")
        family_id = uuid.uuid4()
        live = auth_services._issue_refresh_token(setup, guest["id"], family_id, datetime.now(timezone.utc))

    monkeypatch.setattr(
        auth_services,
        "verify_provider_token",
        lambda provider, token: {"email": "link-race@example.com", "name": "Race", "picture": None},
    )
    real_issue = auth_services._issue_refresh_token
    refresh_holding, go = threading.Event(), threading.Event()

    def _paused_issue(conn, user_id, fam, now):
        if threading.current_thread().name == "refresher":
            refresh_holding.set()
            go.wait(timeout=10)
        return real_issue(conn, user_id, fam, now)

    monkeypatch.setattr(auth_services, "_issue_refresh_token", _paused_issue)
    errors: list[Exception] = []

    def run_refresh() -> None:
        try:
            with db_engine.connect() as c:
                auth_services.refresh(c, live)
                c.commit()
        except Exception as e:
            errors.append(e)

    def run_link() -> None:
        try:
            with db_engine.connect() as c:
                auth_services.link_guest(c, guest["id"], "google", "valid", FakeRedis())
                c.commit()
        except Exception as e:
            errors.append(e)

    try:
        refresher = threading.Thread(target=run_refresh, name="refresher")
        linker = threading.Thread(target=run_link, name="linker")
        refresher.start()
        assert refresh_holding.wait(timeout=10)
        linker.start()
        linker.join(timeout=0.5)  # give the link time to run into the refresh's lock
        go.set()
        refresher.join(timeout=10)
        linker.join(timeout=10)
        assert not refresher.is_alive() and not linker.is_alive()
        assert errors == []

        with db_engine.connect() as check:
            alive = check.execute(
                text("SELECT count(*) FROM refresh_tokens WHERE family_id = :f AND revoked_at IS NULL"),
                {"f": family_id},
            ).scalar_one()
            user_type = check.execute(
                text('SELECT type FROM "Users" WHERE id = :id'), {"id": guest["id"]}
            ).scalar_one()
        assert user_type == "registered"
        assert alive == 0
    finally:
        go.set()
        with db_engine.begin() as cleanup:
            cleanup.execute(text('DELETE FROM "Users" WHERE id = :id'), {"id": guest["id"]})
