from uuid import uuid4

from fastapi.testclient import TestClient

from app.api.rate_limit import RequestRateLimiter
from app.core.security import create_access_token
from app.main import create_app


class FakeRedis:
    def __init__(self) -> None:
        self.counts: dict[str, int] = {}

    def eval(self, _script: str, _key_count: int, key: str, _ttl: int) -> int:
        self.counts[key] = self.counts.get(key, 0) + 1
        return self.counts[key]

    def close(self) -> None:
        return None


def test_rate_limiter_counts_by_identity_and_fixed_window() -> None:
    redis = FakeRedis()
    limiter = RequestRateLimiter("redis://unused", redis_client=redis)

    assert limiter.check("chat:user", "farmer-1", 1, 60, now=121) is None
    assert limiter.check("chat:user", "farmer-1", 1, 60, now=122) == 58
    assert limiter.check("chat:user", "farmer-2", 1, 60, now=122) is None
    assert all("farmer-" not in key for key in redis.counts)


def test_chat_rate_limit_returns_429_and_sets_retry_after() -> None:
    app = create_app()

    class LimitedRequest:
        def __init__(self) -> None:
            self.checks = []

        def first_blocked(self, checks):
            self.checks = checks
            return 9

        def close(self) -> None:
            return None

    limiter = LimitedRequest()
    app.state.request_limiter = limiter
    token = create_access_token(uuid4())

    with TestClient(app) as client:
        response = client.post(
            "/api/v1/conversations/messages",
            headers={"Authorization": f"Bearer {token}"},
            json={"content": "weather?"},
        )

    assert response.status_code == 429
    assert response.headers["Retry-After"] == "9"
    assert "retry in 9 seconds" in response.json()["detail"]
    assert {check[0] for check in limiter.checks} == {"chat:ip", "chat:user"}
