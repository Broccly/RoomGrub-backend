import logging
from dataclasses import dataclass
import redis
from db.redis_circuit import is_open, trip, reset

logger = logging.getLogger(__name__)


@dataclass(frozen=True)
class RateRule:
    key: str
    limit: int
    window_seconds: int


@dataclass(frozen=True)
class RateLimitExceeded:
    retry_after: int
    rules: list[RateRule]


def hit(client: redis.Redis, rules: list[RateRule]) -> RateLimitExceeded | None:
    """Count one attempt against every rule (fixed windows that start at the first hit).

    Returns the exceeded rules and how long until the last of them resets, or None when
    the attempt is allowed. Fails open: when Redis is unavailable every attempt is allowed.
    """
    if not rules or is_open():
        return None
    try:
        # One round trip, atomic: start the window if the key is new, count, read its TTL.
        # SET NX EX + INCR works on every Redis version (EXPIRE NX needs 7.0); INCR keeps the TTL.
        pipe = client.pipeline(transaction=True)
        for rule in rules:
            pipe.set(rule.key, 0, ex=rule.window_seconds, nx=True)
            pipe.incr(rule.key)
            pipe.ttl(rule.key)
        results = pipe.execute()
        reset()
    except redis.RedisError as e:
        trip()
        logger.warning("Redis unavailable, skipping rate limit: %s", e)
        return None

    exceeded: list[RateRule] = []
    retry_after = 0
    for i, rule in enumerate(rules):
        count, ttl = int(results[3 * i + 1]), int(results[3 * i + 2])
        if count > rule.limit:
            exceeded.append(rule)
            retry_after = max(retry_after, ttl if ttl > 0 else rule.window_seconds)
    return RateLimitExceeded(retry_after=retry_after, rules=exceeded) if exceeded else None
