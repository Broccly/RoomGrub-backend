import logging
import redis
from fastapi import Depends, HTTPException, Request, status
from db.config import get_guest_signup_global_limit_per_hour
from db.redis_client import redis_conn
from app.cache.rate_limiter import RateRule, hit
from app.utils.client_ip import get_client_ip_key

logger = logging.getLogger(__name__)

GUEST_SIGNUP_SCOPE = "guest_signup"
GUEST_SIGNUP_BURST_LIMIT = 5        # per IP per 10 minutes
GUEST_SIGNUP_DAILY_LIMIT = 20       # per IP per day


def _key(scope: str, window: str, bucket: str) -> str:
    return f"rl:{scope}:{window}:{bucket}"


def enforce(redis_client: redis.Redis, scope: str, rules: list[RateRule], detail: str) -> None:
    exceeded = hit(redis_client, rules)
    if exceeded is None:
        return
    for rule in exceeded.rules:
        if rule.key.endswith(":global"):
            logger.warning("Global rate limit reached for %s: %s", scope, rule.key)
    raise HTTPException(
        status_code=status.HTTP_429_TOO_MANY_REQUESTS,
        detail=detail,
        headers={"Retry-After": str(exceeded.retry_after)},
    )


def guest_signup_rate_limit(
    request: Request,
    redis_client: redis.Redis = Depends(redis_conn),
) -> None:
    # Counts every attempt, including ones that later fail validation.
    ip = get_client_ip_key(request)
    rules = [
        RateRule(_key(GUEST_SIGNUP_SCOPE, "10m", ip), GUEST_SIGNUP_BURST_LIMIT, 600),
        RateRule(_key(GUEST_SIGNUP_SCOPE, "1d", ip), GUEST_SIGNUP_DAILY_LIMIT, 86400),
        RateRule(_key(GUEST_SIGNUP_SCOPE, "1h", "global"), get_guest_signup_global_limit_per_hour(), 3600),
    ]
    enforce(redis_client, GUEST_SIGNUP_SCOPE, rules, "Too many sign-up attempts. Try again later.")
