from urllib.parse import parse_qs, urlparse

import pytest

from app.utils import r2_storage


@pytest.fixture
def r2_env(monkeypatch):
    monkeypatch.setenv("R2_ACCOUNT_ID", "acct")
    monkeypatch.setenv("R2_ACCESS_KEY_ID", "key")
    monkeypatch.setenv("R2_SECRET_ACCESS_KEY", "secret")
    monkeypatch.setenv("R2_BUCKET", "avatars")
    monkeypatch.setenv("AVATAR_PUBLIC_BASE_URL", "https://avatars.example.com/")


class TestPresignPut:
    def test_signs_content_type_and_length(self, r2_env):
        url = r2_storage.presign_put("tmp/avatars/1/abc.jpg", "image/jpeg", 1234, 300)

        parsed = urlparse(url)
        query = parse_qs(parsed.query)
        assert parsed.netloc == "acct.r2.cloudflarestorage.com"
        assert parsed.path == "/avatars/tmp/avatars/1/abc.jpg"
        assert query["X-Amz-SignedHeaders"] == ["content-length;content-type;host"]
        assert query["X-Amz-Expires"] == ["300"]

    def test_not_configured_raises(self, monkeypatch):
        monkeypatch.delenv("R2_BUCKET", raising=False)
        assert not r2_storage.is_configured()
        with pytest.raises(r2_storage.StorageNotConfiguredError):
            r2_storage.presign_put("k", "image/jpeg", 1, 300)


class TestPublicUrls:
    def test_public_url_round_trip(self, r2_env):
        url = r2_storage.public_url("avatars/1/abc.jpg")
        assert url == "https://avatars.example.com/avatars/1/abc.jpg"
        assert r2_storage.key_from_public_url(url) == "avatars/1/abc.jpg"

    @pytest.mark.parametrize("url", [
        None,
        "",
        "https://lh3.googleusercontent.com/a/photo.png",
        "https://avatars.example.com.evil.com/avatars/1/abc.jpg",
        "https://avatars.example.com",
    ])
    def test_key_from_public_url_ignores_other_urls(self, r2_env, url):
        assert r2_storage.key_from_public_url(url) is None


def test_delete_never_raises_when_not_configured(monkeypatch):
    monkeypatch.delenv("R2_BUCKET", raising=False)
    r2_storage.delete("avatars/1/abc.jpg")
