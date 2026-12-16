"""Shared fixed-window request limits for abuse-prone API operations."""

import hashlib
import logging
import math
import time
from threading import Lock

from redis import Redis
from redis.exceptions import RedisError

logger = logging.getLogger(__name__)

_INCREMENT_WITH_TTL = """
local count = redis.call('INCR', KEYS[1])
if count == 1 then
    redis.call('EXPIRE', KEYS[1], ARGV[1])
end
return count
"""


class RequestRateLimiter:
    def __init__(self, redis_url: str, *, redis_client: Redis | None = None) -> None:
        self._redis = redis_client or Redis.from_url(
            redis_url,
            decode_responses=True,
            socket_connect_timeout=0.2,
            socket_timeout=0.2,
        )
        self._lock = Lock()
        self._local_counts: dict[str, tuple[int, float]] = {}
        self._redis_unavailable_until = 0.0

    def first_blocked(self, checks: list[tuple[str, str, int, int]]) -> int | None:
        for scope, identity, limit, window_seconds in checks:
            retry_after = self.check(scope, identity, limit, window_seconds)
            if retry_after is not None:
                return retry_after
        return None

    def check(
        self,
        scope: str,
        identity: str,
        limit: int,
        window_seconds: int,
        *,
        now: float | None = None,
    ) -> int | None:
        current_time = time.time() if now is None else now
        window = int(current_time // window_seconds)
        retry_after = max(1, math.ceil((window + 1) * window_seconds - current_time))
        fingerprint = hashlib.sha256(identity.encode("utf-8")).hexdigest()
        key = f"request-limit:{scope}:{fingerprint}:{window}"
        count = self._increment(
            key, window_seconds, current_time, (window + 1) * window_seconds
        )
        return retry_after if count > limit else None

    def close(self) -> None:
        self._redis.close()

    def _increment(
        self, key: str, window_seconds: int, now: float, expires_at: float
    ) -> int:
        if now >= self._redis_unavailable_until:
            try:
                return int(self._redis.eval(_INCREMENT_WITH_TTL, 1, key, window_seconds))
            except RedisError as error:
                self._redis_unavailable_until = now + 60
                logger.warning(
                    "Shared request limiting unavailable; using process-local limits (%s)",
                    type(error).__name__,
                )
        with self._lock:
            if len(self._local_counts) > 4096:
                self._local_counts = {
                    cached_key: entry
                    for cached_key, entry in self._local_counts.items()
                    if entry[1] > now
                }
            previous_count, previous_expiry = self._local_counts.get(key, (0, expires_at))
            count = previous_count + 1 if previous_expiry > now else 1
            self._local_counts[key] = (count, expires_at)
            return count
