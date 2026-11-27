import json

import pytest
from sqlalchemy import text

from app.dependencies.rate_limit import GUEST_SIGNUP_BURST_LIMIT, GUEST_SIGNUP_DAILY_LIMIT
from db import redis_circuit

GUEST_URL = "/api/v1/auth/guest"
REFRESH_URL = "/api/v1/auth/refresh"
LOGOUT_URL = "/api/v1/auth/logout"


def _bearer(body: dict) -> dict[str, str]:
    return {"Authorization": f"Bearer {body['access_token']}"}


@pytest.fixture
def trusted_proxy(monkeypatch):
    """Behave as if behind Vercel: the real client IP comes from x-real-ip."""
    monkeypatch.setenv("TRUSTED_PROXY_IP_HEADER", "x-real-ip")


def _signup(test_client, ip: str | None = None, name: str = "Ravi"):
    headers = {"x-real-ip": ip} if ip else {}
    return test_client.post(GUEST_URL, json={"name": name}, headers=headers)


class TestGuestSignup:
    def test_creates_guest_and_returns_token_pair(self, test_client, conn, fake_redis):
        r = test_client.post(GUEST_URL, json={"name": "  Ravi  "})

        assert r.status_code == 201
        body = r.json()
        assert body["access_token"] and body["refresh_token"]
        assert body["token_type"] == "bearer"
        assert body["expires_in"] > 0
        user = body["user"]
        assert user["name"] == "Ravi"
        assert user["email"] is None
        assert user["profile"] is None
        assert user["type"] == "guest"

        row = conn.execute(
            text('SELECT email, name, type, uid FROM "Users" WHERE id = :id'), {"id": user["id"]}
        ).fetchone()
        assert row.email is None
        assert row.name == "Ravi"
        assert row.type == "guest"
        assert row.uid

        # No welcome email: there is no address to send it to.
        assert "rg:emails" not in fake_redis.streams

    def test_access_token_authenticates_and_carries_type(self, test_client, fake_redis):
        body = _signup(test_client).json()

        r = test_client.get("/api/v1/users/me", headers=_bearer(body))
        assert r.status_code == 200
        assert r.json()["type"] == "guest"

        cached = json.loads(fake_redis.get(f"auth:user:{body['user']['id']}"))
        assert cached["type"] == "guest"

    def test_refresh_and_logout_work_for_guest(self, test_client):
        body = _signup(test_client).json()

        r = test_client.post(REFRESH_URL, json={"refresh_token": body["refresh_token"]})
        assert r.status_code == 200
        new_refresh = r.json()["refresh_token"]

        assert test_client.post(LOGOUT_URL, json={"refresh_token": new_refresh}).status_code == 204
        assert test_client.post(REFRESH_URL, json={"refresh_token": new_refresh}).status_code == 401

    def test_guest_can_create_room_and_is_admin(self, test_client):
        body = _signup(test_client).json()

        r = test_client.post("/api/v1/rooms", json={"name": "Flat 4B"}, headers=_bearer(body))
        assert r.status_code == 201
        assert r.json()["admin_user_id"] == body["user"]["id"]

    def test_login_response_includes_type(self, test_client, monkeypatch):
        from app.services.auth import auth_services

        monkeypatch.setattr(
            auth_services,
            "verify_provider_token",
            lambda provider, token: {"email": "reg@example.com", "name": "Reg", "picture": None},
        )
        r = test_client.post("/api/v1/auth/login", json={"provider": "google", "token": "t"})
        assert r.status_code == 200
        assert r.json()["user"]["type"] == "registered"

    @pytest.mark.parametrize(
        "body",
        [
            {"name": ""},
            {"name": "   "},
            {"name": "x" * 51},
            {},
            {"name": "Ravi", "avatar": "https://example.com/a.png"},
        ],
    )
    def test_invalid_body_is_422(self, test_client, body):
        assert test_client.post(GUEST_URL, json=body).status_code == 422

    def test_missing_body_is_422(self, test_client):
        assert test_client.post(GUEST_URL).status_code == 422


class TestGuestSignupRateLimit:
    def test_burst_limit_per_ip(self, test_client, trusted_proxy):
        for _ in range(GUEST_SIGNUP_BURST_LIMIT):
            assert _signup(test_client, "203.0.113.7").status_code == 201

        r = _signup(test_client, "203.0.113.7")
        assert r.status_code == 429
        assert r.json()["detail"] == "Too many sign-up attempts. Try again later."
        assert 0 < int(r.headers["Retry-After"]) <= 600

    def test_other_ip_has_its_own_bucket(self, test_client, trusted_proxy):
        for _ in range(GUEST_SIGNUP_BURST_LIMIT + 1):
            _signup(test_client, "203.0.113.7")

        assert _signup(test_client, "198.51.100.9").status_code == 201

    def test_ipv6_is_bucketed_by_64(self, test_client, trusted_proxy):
        for i in range(GUEST_SIGNUP_BURST_LIMIT):
            assert _signup(test_client, f"2409:4060:1a2b:3c4d::{i + 1:x}").status_code == 201

        # A different address in the same /64 is the same subscriber.
        assert _signup(test_client, "2409:4060:1a2b:3c4d:ffff::1").status_code == 429
        # A different /64 is not.
        assert _signup(test_client, "2409:4060:1a2b:3c4e::1").status_code == 201

    def test_burst_window_resets(self, test_client, trusted_proxy, fake_redis):
        for _ in range(GUEST_SIGNUP_BURST_LIMIT + 1):
            _signup(test_client, "203.0.113.7")

        fake_redis.now += 601
        assert _signup(test_client, "203.0.113.7").status_code == 201

    def test_daily_limit_per_ip(self, test_client, trusted_proxy, fake_redis):
        # Every attempt counts toward both windows, including the ones the burst limit refuses.
        attempts = 0
        while True:
            r = _signup(test_client, "203.0.113.7")
            attempts += 1
            if r.status_code == 429 and int(r.headers["Retry-After"]) > 600:
                break
            if r.status_code == 429:
                fake_redis.now += 601  # wait out the 10-minute window
            assert attempts <= GUEST_SIGNUP_DAILY_LIMIT + 1, "daily cap never reached"

        assert attempts == GUEST_SIGNUP_DAILY_LIMIT + 1
        assert fake_redis.now < 86400

    def test_global_cap_across_ips(self, test_client, trusted_proxy, monkeypatch):
        monkeypatch.setenv("GUEST_SIGNUP_GLOBAL_LIMIT_PER_HOUR", "3")
        for i in range(3):
            assert _signup(test_client, f"198.51.100.{i + 1}").status_code == 201

        r = _signup(test_client, "198.51.100.200")
        assert r.status_code == 429
        assert 0 < int(r.headers["Retry-After"]) <= 3600

    def test_forged_header_ignored_without_trusted_proxy(self, test_client, monkeypatch):
        monkeypatch.delenv("TRUSTED_PROXY_IP_HEADER", raising=False)
        for i in range(GUEST_SIGNUP_BURST_LIMIT):
            assert _signup(test_client, f"10.0.0.{i + 1}").status_code == 201

        # A fresh fake IP does not buy a fresh bucket.
        assert _signup(test_client, "10.0.0.250").status_code == 429

    def test_invalid_attempts_count(self, test_client, trusted_proxy):
        for _ in range(GUEST_SIGNUP_BURST_LIMIT):
            r = test_client.post(GUEST_URL, json={"name": ""}, headers={"x-real-ip": "203.0.113.7"})
            assert r.status_code == 422

        assert _signup(test_client, "203.0.113.7").status_code == 429

    def test_fails_open_when_redis_is_down(self, test_client, trusted_proxy, fake_redis):
        fake_redis.fail = True
        for _ in range(GUEST_SIGNUP_BURST_LIMIT + 1):
            assert _signup(test_client, "203.0.113.7").status_code == 201
        assert redis_circuit.is_open()
