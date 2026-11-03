import pytest
from app.utils import r2_storage
from tests.e2e.conftest import auth_headers

GOOGLE_PHOTO = "https://lh3.googleusercontent.com/a/photo.png"
AVATAR_BASE = "https://avatars.example.com"
R2_ENV = ("R2_ACCOUNT_ID", "R2_ACCESS_KEY_ID", "R2_SECRET_ACCESS_KEY", "R2_BUCKET", "AVATAR_PUBLIC_BASE_URL")


class FakeStorage:
    """In-memory stand-in for the R2 calls in app/utils/r2_storage.py."""

    def __init__(self) -> None:
        self.objects: dict[str, dict] = {}
        self.deleted: list[str] = []

    def presign_put(self, key: str, content_type: str, size: int, expires_in: int) -> str:
        return f"https://r2.example.com/{key}?signed-for={content_type},{size}"

    def head(self, key: str) -> dict | None:
        return self.objects.get(key)

    def copy(self, source_key: str, dest_key: str, content_type: str) -> None:
        self.objects[dest_key] = {**self.objects[source_key], "content_type": content_type}

    def delete(self, key: str) -> None:
        self.objects.pop(key, None)
        self.deleted.append(key)

    def upload(self, key: str, content_type: str, size: int = 1000) -> None:
        # What the client's PUT to the presigned URL does.
        self.objects[key] = {"size": size, "content_type": content_type}


@pytest.fixture
def fake_storage(monkeypatch):
    storage = FakeStorage()
    for name in ("presign_put", "head", "copy", "delete"):
        monkeypatch.setattr(r2_storage, name, getattr(storage, name))
    # public_url / key_from_public_url stay real; they only need the base URL.
    monkeypatch.setenv("AVATAR_PUBLIC_BASE_URL", AVATAR_BASE)
    return storage


def _upload_avatar(test_client, user, storage, mime_type="image/jpeg", size=1000) -> str:
    body = test_client.post(
        "/api/v1/users/me/avatar/upload-url",
        json={"mime_type": mime_type, "size": size},
        headers=auth_headers(user),
    ).json()
    storage.upload(body["upload_key"], mime_type, size)
    return body["upload_key"]


class TestUsersUnauthenticated:
    @pytest.mark.parametrize("method, path", [
        ("get", "/api/v1/users/me"),
        ("patch", "/api/v1/users/me"),
        ("post", "/api/v1/users/me/avatar/upload-url"),
        ("post", "/api/v1/users/me/avatar/confirm"),
        ("delete", "/api/v1/users/me/avatar"),
    ])
    def test_requires_auth(self, test_client, method, path):
        assert test_client.request(method, path, json={}).status_code == 401


class TestGetMe:
    def test_returns_profile_and_type(self, test_client, make_user):
        user = make_user("me@example.com", name="Me", profile=GOOGLE_PHOTO)
        r = test_client.get("/api/v1/users/me", headers=auth_headers(user))
        assert r.status_code == 200
        assert r.json() == {
            "id": user["id"],
            "email": "me@example.com",
            "name": "Me",
            "profile": GOOGLE_PHOTO,
            "type": "registered",
        }


class TestUpdateMe:
    def test_update_name(self, test_client, make_user):
        user = make_user("rename-me@example.com", name="Old", profile=GOOGLE_PHOTO)
        r = test_client.patch("/api/v1/users/me", json={"name": "  New Name  "}, headers=auth_headers(user))
        assert r.status_code == 200
        assert r.json()["name"] == "New Name"
        assert r.json()["profile"] == GOOGLE_PHOTO

    def test_invalid_bodies_are_422(self, test_client, make_user):
        user = make_user("bad-name-me@example.com")
        for body in [{}, {"name": None}, {"name": ""}, {"name": "   "}, {"name": "x" * 51}]:
            r = test_client.patch("/api/v1/users/me", json=body, headers=auth_headers(user))
            assert r.status_code == 422, body

    def test_avatar_cannot_be_set_by_url(self, test_client, make_user):
        user = make_user("url-avatar-me@example.com", name="Me")
        r = test_client.patch(
            "/api/v1/users/me", json={"name": "Me", "avatar": GOOGLE_PHOTO}, headers=auth_headers(user)
        )
        assert r.status_code == 422

    def test_edit_invalidates_cache_and_shows_in_room(self, test_client, make_user, make_room, fake_redis):
        user = make_user("cache-me@example.com", name="Before")
        room = make_room(user)
        headers = auth_headers(user)
        # Any authenticated request fills the auth:user cache.
        test_client.get("/api/v1/rooms", headers=headers)
        assert fake_redis.get(f"auth:user:{user['id']}") is not None

        test_client.patch("/api/v1/users/me", json={"name": "After"}, headers=headers)

        assert fake_redis.get(f"auth:user:{user['id']}") is None
        members = test_client.get(f"/api/v1/rooms/{room['id']}/members", headers=headers).json()
        assert members[0]["name"] == "After"


class TestAvatarUploadUrl:
    def test_returns_signed_url_under_users_tmp_prefix(self, test_client, make_user, fake_storage):
        user = make_user("upload-url@example.com")
        r = test_client.post(
            "/api/v1/users/me/avatar/upload-url",
            json={"mime_type": "image/png", "size": 5000},
            headers=auth_headers(user),
        )
        assert r.status_code == 200
        body = r.json()
        assert body["upload_key"].startswith(f"tmp/avatars/{user['id']}/")
        assert body["upload_key"].endswith(".png")
        assert body["upload_url"].startswith(f"https://r2.example.com/{body['upload_key']}")
        assert body["headers"] == {"Content-Type": "image/png"}
        assert body["expires_in"] == 300

    def test_each_upload_gets_a_new_key(self, test_client, make_user, fake_storage):
        user = make_user("new-key@example.com")
        keys = {_upload_avatar(test_client, user, fake_storage) for _ in range(2)}
        assert len(keys) == 2

    def test_rejects_other_types_and_sizes(self, test_client, make_user, fake_storage):
        user = make_user("bad-upload@example.com")
        headers = auth_headers(user)
        assert test_client.post(
            "/api/v1/users/me/avatar/upload-url", json={"mime_type": "image/gif", "size": 100}, headers=headers
        ).status_code == 422
        for size in [0, -1, 2 * 1024 * 1024 + 1]:
            r = test_client.post(
                "/api/v1/users/me/avatar/upload-url", json={"mime_type": "image/jpeg", "size": size}, headers=headers
            )
            assert r.status_code == 400, size

    def test_503_when_r2_not_configured(self, test_client, make_user, monkeypatch):
        for name in R2_ENV:
            monkeypatch.delenv(name, raising=False)
        user = make_user("no-r2@example.com")
        r = test_client.post(
            "/api/v1/users/me/avatar/upload-url",
            json={"mime_type": "image/jpeg", "size": 100},
            headers=auth_headers(user),
        )
        assert r.status_code == 503


class TestAvatarConfirm:
    def test_confirm_sets_avatar(self, test_client, make_user, make_room, fake_storage, fake_redis):
        user = make_user("confirm@example.com", profile=GOOGLE_PHOTO)
        room = make_room(user)
        headers = auth_headers(user)
        upload_key = _upload_avatar(test_client, user, fake_storage, "image/webp")
        test_client.get("/api/v1/rooms", headers=headers)  # fills the auth:user cache

        r = test_client.post("/api/v1/users/me/avatar/confirm", json={"upload_key": upload_key}, headers=headers)

        assert r.status_code == 200
        final_key = upload_key.removeprefix("tmp/")
        assert r.json()["profile"] == f"{AVATAR_BASE}/{final_key}"
        assert final_key in fake_storage.objects
        assert upload_key not in fake_storage.objects
        # The replaced Google photo is not ours, so nothing else is deleted.
        assert fake_storage.deleted == [upload_key]
        assert fake_redis.get(f"auth:user:{user['id']}") is None
        members = test_client.get(f"/api/v1/rooms/{room['id']}/members", headers=headers).json()
        assert members[0]["profile"] == f"{AVATAR_BASE}/{final_key}"

    def test_replacing_an_avatar_deletes_the_old_object(self, test_client, make_user, fake_storage):
        user = make_user("replace@example.com")
        headers = auth_headers(user)
        first = _upload_avatar(test_client, user, fake_storage)
        test_client.post("/api/v1/users/me/avatar/confirm", json={"upload_key": first}, headers=headers)
        second = _upload_avatar(test_client, user, fake_storage)

        r = test_client.post("/api/v1/users/me/avatar/confirm", json={"upload_key": second}, headers=headers)

        assert r.json()["profile"] == f"{AVATAR_BASE}/{second.removeprefix('tmp/')}"
        assert first.removeprefix("tmp/") in fake_storage.deleted
        assert first.removeprefix("tmp/") not in fake_storage.objects

    def test_rejects_another_users_key(self, test_client, make_user, fake_storage):
        owner = make_user("key-owner@example.com")
        thief = make_user("key-thief@example.com")
        upload_key = _upload_avatar(test_client, owner, fake_storage)

        r = test_client.post(
            "/api/v1/users/me/avatar/confirm", json={"upload_key": upload_key}, headers=auth_headers(thief)
        )
        assert r.status_code == 400
        assert upload_key in fake_storage.objects

    def test_rejects_malformed_keys(self, test_client, make_user, fake_storage):
        user = make_user("bad-key@example.com")
        uid = user["id"]
        for key in [
            f"avatars/{uid}/{'a' * 32}.jpg",
            f"tmp/avatars/{uid}/{'a' * 32}.gif",
            f"tmp/avatars/{uid}/../{uid + 1}/{'a' * 32}.jpg",
            f"tmp/avatars/{uid}/short.jpg",
            "https://evil.example.com/a.jpg",
        ]:
            r = test_client.post("/api/v1/users/me/avatar/confirm", json={"upload_key": key}, headers=auth_headers(user))
            assert r.status_code == 400, key

    def test_rejects_missing_upload(self, test_client, make_user, fake_storage):
        user = make_user("missing@example.com")
        key = f"tmp/avatars/{user['id']}/{'b' * 32}.jpg"
        r = test_client.post("/api/v1/users/me/avatar/confirm", json={"upload_key": key}, headers=auth_headers(user))
        assert r.status_code == 400
        assert r.json()["detail"] == "Upload not found or expired"

    def test_rejects_upload_that_does_not_match(self, test_client, make_user, fake_storage):
        user = make_user("mismatch@example.com", profile=GOOGLE_PHOTO)
        headers = auth_headers(user)
        wrong_type = _upload_avatar(test_client, user, fake_storage, "image/jpeg")
        fake_storage.objects[wrong_type]["content_type"] = "text/html"
        too_big = _upload_avatar(test_client, user, fake_storage, "image/jpeg")
        fake_storage.objects[too_big]["size"] = 3 * 1024 * 1024

        for key in [wrong_type, too_big]:
            r = test_client.post("/api/v1/users/me/avatar/confirm", json={"upload_key": key}, headers=headers)
            assert r.status_code == 400, key
        assert test_client.get("/api/v1/users/me", headers=headers).json()["profile"] == GOOGLE_PHOTO


class TestAvatarRemove:
    def test_remove_clears_profile_and_deletes_our_object(self, test_client, make_user, fake_storage):
        user = make_user("remove@example.com")
        headers = auth_headers(user)
        upload_key = _upload_avatar(test_client, user, fake_storage)
        test_client.post("/api/v1/users/me/avatar/confirm", json={"upload_key": upload_key}, headers=headers)

        r = test_client.delete("/api/v1/users/me/avatar", headers=headers)

        assert r.status_code == 200
        assert r.json()["profile"] is None
        assert upload_key.removeprefix("tmp/") not in fake_storage.objects

    def test_remove_leaves_a_provider_photo_alone(self, test_client, make_user, fake_storage):
        user = make_user("remove-google@example.com", profile=GOOGLE_PHOTO)
        r = test_client.delete("/api/v1/users/me/avatar", headers=auth_headers(user))
        assert r.status_code == 200
        assert r.json()["profile"] is None
        assert fake_storage.deleted == []
