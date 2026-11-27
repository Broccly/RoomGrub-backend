from types import SimpleNamespace

from app.dependencies import current_user
from app.utils.jwt_utils import create_jwt


def test_cached_user_without_type_is_registered(monkeypatch):
    # Entries cached before Phase C carry no type.
    monkeypatch.setenv("JWT_SECRET", "unit-test-secret")
    monkeypatch.setattr(
        current_user,
        "get_cached_user",
        lambda client, user_id: {"id": 7, "email": "a@example.com", "name": "A", "profile": None},
    )
    token = create_jwt({"id": 7, "email": "a@example.com"})

    user = current_user.get_current_user(SimpleNamespace(credentials=token), conn=None, redis_client=None)

    assert user["type"] == "registered"
