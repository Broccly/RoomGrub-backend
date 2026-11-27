from types import SimpleNamespace

import pytest

from app.utils.client_ip import get_client_ip_key


def _request(headers: dict[str, str] | None = None, host: str | None = "192.0.2.1"):
    # Starlette's Headers lookup is case-insensitive; lower-cased keys are enough here.
    return SimpleNamespace(
        headers={k.lower(): v for k, v in (headers or {}).items()},
        client=SimpleNamespace(host=host) if host else None,
    )


@pytest.fixture
def trusted(monkeypatch):
    monkeypatch.setenv("TRUSTED_PROXY_IP_HEADER", "x-real-ip")


@pytest.fixture
def untrusted(monkeypatch):
    monkeypatch.delenv("TRUSTED_PROXY_IP_HEADER", raising=False)


class TestGetClientIpKey:
    def test_uses_trusted_header(self, trusted):
        assert get_client_ip_key(_request({"x-real-ip": "203.0.113.7"})) == "203.0.113.7"

    def test_ignores_header_without_trusted_proxy(self, untrusted):
        assert get_client_ip_key(_request({"x-real-ip": "203.0.113.7"})) == "192.0.2.1"

    def test_takes_first_entry_of_a_list(self, trusted):
        assert get_client_ip_key(_request({"x-real-ip": "203.0.113.7, 10.0.0.1"})) == "203.0.113.7"

    @pytest.mark.parametrize("value", ["not-an-ip", ""])
    def test_invalid_header_falls_back_to_peer(self, trusted, value):
        assert get_client_ip_key(_request({"x-real-ip": value})) == "192.0.2.1"

    def test_missing_header_falls_back_to_peer(self, trusted):
        assert get_client_ip_key(_request()) == "192.0.2.1"

    def test_unparseable_peer_is_unknown(self, untrusted):
        assert get_client_ip_key(_request(host="testclient")) == "unknown"
        assert get_client_ip_key(_request(host=None)) == "unknown"

    def test_ipv6_is_grouped_by_64(self, trusted):
        a = get_client_ip_key(_request({"x-real-ip": "2409:4060:1a2b:3c4d:5e6f:7a8b:9c0d:1e2f"}))
        b = get_client_ip_key(_request({"x-real-ip": "2409:4060:1a2b:3c4d::1"}))
        c = get_client_ip_key(_request({"x-real-ip": "2409:4060:1a2b:3c4e::1"}))
        assert a == b == "2409:4060:1a2b:3c4d::/64"
        assert c != a

    def test_ipv4_mapped_ipv6_becomes_ipv4(self, trusted):
        assert get_client_ip_key(_request({"x-real-ip": "::ffff:203.0.113.7"})) == "203.0.113.7"
