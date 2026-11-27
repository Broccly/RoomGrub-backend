import pytest
import redis

from app.cache.rate_limiter import RateRule, hit
from db import redis_circuit


class _Pipeline:
    def __init__(self, results=None, error=None):
        self._results = results
        self._error = error
        self.calls: list[tuple] = []

    def set(self, *args, **kwargs):
        self.calls.append(("set", args, kwargs))

    def incr(self, *args):
        self.calls.append(("incr", args))

    def ttl(self, *args):
        self.calls.append(("ttl", args))

    def execute(self):
        if self._error:
            raise self._error
        return self._results


class _Client:
    def __init__(self, pipeline: _Pipeline):
        self.pipe = pipeline
        self.pipeline_calls = 0

    def pipeline(self, transaction=True):
        assert transaction
        self.pipeline_calls += 1
        return self.pipe


RULES = [RateRule("rl:t:10m:ip", 5, 600), RateRule("rl:t:1d:ip", 20, 86400)]


@pytest.fixture(autouse=True)
def _reset_circuit():
    redis_circuit.reset()
    yield
    redis_circuit.reset()


class TestHit:
    def test_allows_under_limit(self):
        client = _Client(_Pipeline([True, 1, 600, True, 1, 86400]))
        assert hit(client, RULES) is None
        assert client.pipe.calls[0] == ("set", ("rl:t:10m:ip", 0), {"ex": 600, "nx": True})

    def test_reports_exceeded_rule_and_its_ttl(self):
        client = _Client(_Pipeline([None, 6, 412, None, 6, 80000]))
        exceeded = hit(client, RULES)
        assert exceeded.rules == [RULES[0]]
        assert exceeded.retry_after == 412

    def test_retry_after_is_longest_ttl_of_exceeded_rules(self):
        client = _Client(_Pipeline([None, 9, 412, None, 21, 80000]))
        exceeded = hit(client, RULES)
        assert exceeded.rules == RULES
        assert exceeded.retry_after == 80000

    def test_missing_ttl_falls_back_to_window(self):
        client = _Client(_Pipeline([None, 6, -1, None, 6, 80000]))
        assert hit(client, RULES).retry_after == 600

    def test_redis_error_fails_open_and_trips_circuit(self):
        client = _Client(_Pipeline(error=redis.ConnectionError("down")))
        assert hit(client, RULES) is None
        assert redis_circuit.is_open()

    def test_open_circuit_skips_redis(self):
        redis_circuit.trip()
        client = _Client(_Pipeline([None, 99, 1, None, 99, 1]))
        assert hit(client, RULES) is None
        assert client.pipeline_calls == 0
