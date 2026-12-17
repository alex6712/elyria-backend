"""Unit-тесты ``RedisRateLimiter``."""

import hashlib
import hmac
from datetime import timedelta
from typing import cast, override

import pytest
from redis.asyncio import Redis as AsyncRedis
from redis.exceptions import ConnectionError as RedisConnectionError
from redis.exceptions import DataError as RedisDataError
from redis.exceptions import ResponseError as RedisResponseError
from redis.exceptions import TimeoutError as RedisTimeoutError

from src.shared.application.dto import RateLimitCheck
from src.shared.application.exceptions import (
    InvalidRateLimitParametersError,
    StorageUnavailableError,
)
from src.shared.infrastructure.adapters.persistence import RedisRateLimiter
from tests.fakes.redis import (
    FailingRedisClient,
    FakeRedisClient,
    FakeRedisPipeline,
)

_LIMIT = 5
_WINDOW_SECONDS = 3600

_KEY_SECRET = b"test-rate-limit-key-secret"
"""Секрет подписи идентификаторов счётчиков в тестах."""

_OTHER_KEY_SECRET = b"another-rate-limit-key-secret"
"""Отличный секрет для проверки зависимости ключа от секрета."""


def _digest(subject: str, *, secret: bytes = _KEY_SECRET) -> str:
    """Вычислить ожидаемую подпись источника запроса."""
    return hmac.new(secret, subject.strip().encode("utf-8"), hashlib.sha256).hexdigest()


def _make_limiter() -> tuple[RedisRateLimiter, FakeRedisClient]:
    """Создать ограничитель на фейковом клиенте Redis."""
    client = FakeRedisClient()
    limiter = RedisRateLimiter(cast(AsyncRedis, client), key_secret=_KEY_SECRET)
    return limiter, client


def _check(
    scope: str,
    subject: str,
    *,
    limit: int = _LIMIT,
    window_seconds: int = _WINDOW_SECONDS,
) -> RateLimitCheck:
    """Создать описание проверки для набора."""
    return RateLimitCheck(
        scope=scope,
        subject=subject,
        limit=limit,
        window_seconds=window_seconds,
    )


class _CountingRedisClient(FakeRedisClient):
    """Фейковый клиент, считающий открытые транзакции."""

    def __init__(self) -> None:
        super().__init__()
        self.pipeline_calls = 0

    @override
    def pipeline(self, transaction: bool = True) -> FakeRedisPipeline:
        """Увеличить счётчик транзакций и вернуть pipeline."""
        self.pipeline_calls += 1
        return super().pipeline(transaction=transaction)


class TestRedisRateLimiterKeyFormat:
    """Формат ключа счётчика."""

    async def test_key_is_namespaced_and_starts_with_operation(self) -> None:
        client = FakeRedisClient()
        limiter = RedisRateLimiter(cast(AsyncRedis, client), key_secret=_KEY_SECRET)

        _ = await limiter.acquire(
            "email-verify",
            _check("default", "1.2.3.4", limit=_LIMIT, window_seconds=_WINDOW_SECONDS),
        )

        assert client.keys() == {
            f"rate-limit:email-verify:default:{_digest('1.2.3.4')}"
        }

    async def test_subject_is_not_stored_in_plain_text(self) -> None:
        client = FakeRedisClient()
        limiter = RedisRateLimiter(cast(AsyncRedis, client), key_secret=_KEY_SECRET)

        _ = await limiter.acquire(
            "email-verify",
            _check(
                "default",
                "user@example.com",
                limit=_LIMIT,
                window_seconds=_WINDOW_SECONDS,
            ),
        )

        key = next(iter(client.keys()))
        assert "user@example.com" not in key
        assert "@" not in key

    async def test_subject_is_signed_not_plain_hashed(self) -> None:
        client = FakeRedisClient()
        limiter = RedisRateLimiter(cast(AsyncRedis, client), key_secret=_KEY_SECRET)

        _ = await limiter.acquire(
            "email-verify",
            _check(
                "default",
                "user@example.com",
                limit=_LIMIT,
                window_seconds=_WINDOW_SECONDS,
            ),
        )

        key = next(iter(client.keys()))
        plain_sha256 = hashlib.sha256(b"user@example.com").hexdigest()
        assert plain_sha256 not in key
        assert _digest("user@example.com") in key

    async def test_key_depends_on_secret(self) -> None:
        client = FakeRedisClient()
        limiter = RedisRateLimiter(
            cast(AsyncRedis, client), key_secret=_OTHER_KEY_SECRET
        )

        _ = await limiter.acquire(
            "email-verify",
            _check("default", "1.2.3.4", limit=_LIMIT, window_seconds=_WINDOW_SECONDS),
        )

        expected_key = "rate-limit:email-verify:default:" + _digest(
            "1.2.3.4", secret=_OTHER_KEY_SECRET
        )

        assert client.keys() == {expected_key}

    async def test_key_depends_on_operation(self) -> None:
        client = FakeRedisClient()
        limiter = RedisRateLimiter(cast(AsyncRedis, client), key_secret=_KEY_SECRET)

        _ = await limiter.acquire(
            "email-verify",
            _check("default", "1.2.3.4", limit=_LIMIT, window_seconds=_WINDOW_SECONDS),
        )
        _ = await limiter.acquire(
            "login",
            _check("default", "1.2.3.4", limit=_LIMIT, window_seconds=_WINDOW_SECONDS),
        )

        assert client.keys() == {
            f"rate-limit:email-verify:default:{_digest('1.2.3.4')}",
            f"rate-limit:login:default:{_digest('1.2.3.4')}",
        }

    async def test_operation_is_trimmed(self) -> None:
        client = FakeRedisClient()
        limiter = RedisRateLimiter(cast(AsyncRedis, client), key_secret=_KEY_SECRET)

        _ = await limiter.acquire(
            "  email-verify  ",
            _check("default", "1.2.3.4", limit=_LIMIT, window_seconds=_WINDOW_SECONDS),
        )

        assert client.keys() == {
            f"rate-limit:email-verify:default:{_digest('1.2.3.4')}"
        }

    async def test_trimmed_subject_shares_counter_with_untrimmed(self) -> None:
        limiter, _ = _make_limiter()

        for _ in range(_LIMIT):
            _ = await limiter.acquire(
                "email-verify",
                _check(
                    "default", "1.1.1.1", limit=_LIMIT, window_seconds=_WINDOW_SECONDS
                ),
            )

        decision = await limiter.acquire(
            "email-verify",
            _check(
                "default", "  1.1.1.1  ", limit=_LIMIT, window_seconds=_WINDOW_SECONDS
            ),
        )

        assert decision.allowed is False

    @pytest.mark.parametrize("subject", ["", "   ", "\t\n"])
    async def test_rejects_blank_subject(self, subject: str) -> None:
        limiter, _ = _make_limiter()

        with pytest.raises(InvalidRateLimitParametersError):
            _ = await limiter.acquire(
                "email-verify",
                _check(
                    "default", subject, limit=_LIMIT, window_seconds=_WINDOW_SECONDS
                ),
            )

    @pytest.mark.parametrize(
        "operation",
        ["", "   ", "Email Verify", "email verify", "email:verify", "email/verify"],
    )
    async def test_rejects_malformed_operation(self, operation: str) -> None:
        limiter, _ = _make_limiter()

        with pytest.raises(InvalidRateLimitParametersError):
            _ = await limiter.acquire(
                operation,
                _check(
                    "default", "1.2.3.4", limit=_LIMIT, window_seconds=_WINDOW_SECONDS
                ),
            )


class TestRedisRateLimiterScope:
    """Размерность в ключе счётчика."""

    async def test_key_includes_scope(self) -> None:
        client = FakeRedisClient()
        limiter = RedisRateLimiter(cast(AsyncRedis, client), key_secret=_KEY_SECRET)

        _ = await limiter.acquire(
            "login",
            _check("origin", "1.2.3.4", limit=_LIMIT, window_seconds=_WINDOW_SECONDS),
        )

        assert client.keys() == {f"rate-limit:login:origin:{_digest('1.2.3.4')}"}

    async def test_scope_is_trimmed(self) -> None:
        client = FakeRedisClient()
        limiter = RedisRateLimiter(cast(AsyncRedis, client), key_secret=_KEY_SECRET)

        _ = await limiter.acquire(
            "login",
            _check(
                "  origin  ", "1.2.3.4", limit=_LIMIT, window_seconds=_WINDOW_SECONDS
            ),
        )

        assert client.keys() == {f"rate-limit:login:origin:{_digest('1.2.3.4')}"}

    async def test_scopes_are_isolated(self) -> None:
        limiter, _ = _make_limiter()

        for _ in range(_LIMIT + 1):
            _ = await limiter.acquire(
                "login",
                _check("account", "user", limit=_LIMIT, window_seconds=_WINDOW_SECONDS),
            )

        decision = await limiter.acquire(
            "login",
            _check("pair", "user", limit=_LIMIT, window_seconds=_WINDOW_SECONDS),
        )

        assert decision.allowed is True

    @pytest.mark.parametrize(
        "scope",
        ["", "   ", "Origin", "origin space", "origin:pair", "origin/pair"],
    )
    async def test_rejects_malformed_scope(self, scope: str) -> None:
        limiter, _ = _make_limiter()

        with pytest.raises(InvalidRateLimitParametersError):
            _ = await limiter.acquire(
                "login",
                _check(scope, "user", limit=_LIMIT, window_seconds=_WINDOW_SECONDS),
            )


class TestRedisRateLimiterAcquireAllowed:
    """Поведение в пределах лимита."""

    async def test_first_request_allowed(self) -> None:
        limiter, _ = _make_limiter()

        decision = await limiter.acquire(
            "email-verify",
            _check(
                "default",
                "subject@example.com",
                limit=_LIMIT,
                window_seconds=_WINDOW_SECONDS,
            ),
        )

        assert decision.allowed is True

    async def test_reports_configured_limit(self) -> None:
        limiter, _ = _make_limiter()

        decision = await limiter.acquire(
            "email-verify",
            _check(
                "default",
                "subject@example.com",
                limit=_LIMIT,
                window_seconds=_WINDOW_SECONDS,
            ),
        )

        assert decision.limit == _LIMIT

    async def test_remaining_decreases(self) -> None:
        limiter, _ = _make_limiter()

        first = await limiter.acquire(
            "email-verify",
            _check(
                "default",
                "subject@example.com",
                limit=_LIMIT,
                window_seconds=_WINDOW_SECONDS,
            ),
        )
        second = await limiter.acquire(
            "email-verify",
            _check(
                "default",
                "subject@example.com",
                limit=_LIMIT,
                window_seconds=_WINDOW_SECONDS,
            ),
        )

        assert first.remaining == _LIMIT - 1
        assert second.remaining == _LIMIT - 2

    async def test_retry_after_is_zero_when_allowed(self) -> None:
        limiter, _ = _make_limiter()

        decision = await limiter.acquire(
            "email-verify",
            _check(
                "default",
                "subject@example.com",
                limit=_LIMIT,
                window_seconds=_WINDOW_SECONDS,
            ),
        )

        assert decision.retry_after == 0

    async def test_reset_after_matches_window(self) -> None:
        limiter, _ = _make_limiter()

        decision = await limiter.acquire(
            "email-verify",
            _check(
                "default",
                "subject@example.com",
                limit=_LIMIT,
                window_seconds=_WINDOW_SECONDS,
            ),
        )

        assert decision.reset_after == _WINDOW_SECONDS

    async def test_requests_below_limit_are_allowed(self) -> None:
        limiter, _ = _make_limiter()

        decisions = [
            await limiter.acquire(
                "email-verify",
                _check(
                    "default",
                    "subject@example.com",
                    limit=_LIMIT,
                    window_seconds=_WINDOW_SECONDS,
                ),
            )
            for _ in range(_LIMIT)
        ]

        assert all(d.allowed for d in decisions)


class TestRedisRateLimiterAcquireExceeded:
    """Поведение при исчерпании лимита."""

    async def test_request_over_limit_is_denied(self) -> None:
        limiter, _ = _make_limiter()

        for _ in range(_LIMIT):
            _ = await limiter.acquire(
                "email-verify",
                _check(
                    "default",
                    "subject@example.com",
                    limit=_LIMIT,
                    window_seconds=_WINDOW_SECONDS,
                ),
            )

        decision = await limiter.acquire(
            "email-verify",
            _check(
                "default",
                "subject@example.com",
                limit=_LIMIT,
                window_seconds=_WINDOW_SECONDS,
            ),
        )

        assert decision.allowed is False

    async def test_remaining_is_zero_when_denied(self) -> None:
        limiter, _ = _make_limiter()
        decisions = [
            await limiter.acquire(
                "email-verify",
                _check(
                    "default",
                    "subject@example.com",
                    limit=_LIMIT,
                    window_seconds=_WINDOW_SECONDS,
                ),
            )
            for _ in range(_LIMIT + 1)
        ]

        assert decisions[-1].remaining == 0

    async def test_retry_after_is_positive_when_denied(self) -> None:
        limiter, _ = _make_limiter()
        decisions = [
            await limiter.acquire(
                "email-verify",
                _check(
                    "default",
                    "subject@example.com",
                    limit=_LIMIT,
                    window_seconds=_WINDOW_SECONDS,
                ),
            )
            for _ in range(_LIMIT + 1)
        ]

        assert decisions[-1].retry_after > 0

    async def test_retry_after_decreases_over_window(self) -> None:
        limiter, client = _make_limiter()

        for _ in range(_LIMIT + 1):
            _ = await limiter.acquire(
                "email-verify",
                _check(
                    "default",
                    "subject@example.com",
                    limit=_LIMIT,
                    window_seconds=_WINDOW_SECONDS,
                ),
            )

        client.advance(timedelta(seconds=1800))
        decision = await limiter.acquire(
            "email-verify",
            _check(
                "default",
                "subject@example.com",
                limit=_LIMIT,
                window_seconds=_WINDOW_SECONDS,
            ),
        )

        assert decision.retry_after == _WINDOW_SECONDS - 1800


class TestRedisRateLimiterWindow:
    """Поведение неподвижного окна."""

    async def test_window_resets_after_expiry(self) -> None:
        limiter, client = _make_limiter()

        for _ in range(_LIMIT + 1):
            _ = await limiter.acquire(
                "email-verify",
                _check(
                    "default",
                    "subject@example.com",
                    limit=_LIMIT,
                    window_seconds=_WINDOW_SECONDS,
                ),
            )

        client.advance(timedelta(seconds=_WINDOW_SECONDS))
        decision = await limiter.acquire(
            "email-verify",
            _check(
                "default",
                "subject@example.com",
                limit=_LIMIT,
                window_seconds=_WINDOW_SECONDS,
            ),
        )

        assert decision.allowed is True

    async def test_window_is_not_extended_by_activity(self) -> None:
        limiter, client = _make_limiter()

        _ = await limiter.acquire(
            "email-verify",
            _check(
                "default",
                "subject@example.com",
                limit=_LIMIT,
                window_seconds=_WINDOW_SECONDS,
            ),
        )
        client.advance(timedelta(seconds=1800))
        decision = await limiter.acquire(
            "email-verify",
            _check(
                "default",
                "subject@example.com",
                limit=_LIMIT,
                window_seconds=_WINDOW_SECONDS,
            ),
        )

        assert decision.reset_after == _WINDOW_SECONDS - 1800

    async def test_counter_starts_from_one_in_new_window(self) -> None:
        limiter, client = _make_limiter()

        _ = await limiter.acquire(
            "email-verify",
            _check(
                "default",
                "subject@example.com",
                limit=_LIMIT,
                window_seconds=_WINDOW_SECONDS,
            ),
        )
        client.advance(timedelta(seconds=_WINDOW_SECONDS))

        decision = await limiter.acquire(
            "email-verify",
            _check(
                "default",
                "subject@example.com",
                limit=_LIMIT,
                window_seconds=_WINDOW_SECONDS,
            ),
        )

        assert decision.remaining == _LIMIT - 1


class TestRedisRateLimiterKeyIsolation:
    """Изоляция счётчиков разных ключей."""

    async def test_keys_do_not_interfere(self) -> None:
        limiter, _ = _make_limiter()

        for _ in range(_LIMIT + 1):
            _ = await limiter.acquire(
                "email-verify",
                _check(
                    "default", "1.1.1.1", limit=_LIMIT, window_seconds=_WINDOW_SECONDS
                ),
            )

        decision = await limiter.acquire(
            "email-verify",
            _check("default", "2.2.2.2", limit=_LIMIT, window_seconds=_WINDOW_SECONDS),
        )

        assert decision.allowed is True

    async def test_same_key_shares_counter(self) -> None:
        limiter, _ = _make_limiter()

        for _ in range(_LIMIT):
            _ = await limiter.acquire(
                "email-verify",
                _check(
                    "default", "1.1.1.1", limit=_LIMIT, window_seconds=_WINDOW_SECONDS
                ),
            )

        decision = await limiter.acquire(
            "email-verify",
            _check("default", "1.1.1.1", limit=_LIMIT, window_seconds=_WINDOW_SECONDS),
        )

        assert decision.allowed is False


class TestRedisRateLimiterAcquireMany:
    """Транзакционная проверка нескольких условий."""

    async def test_all_checks_allowed(self) -> None:
        limiter, _ = _make_limiter()

        result = await limiter.acquire(
            "login",
            _check("origin", "1.2.3.4", limit=20, window_seconds=300),
            _check("account", "user", limit=10, window_seconds=900),
            _check("pair", "1.2.3.4\x00user", limit=5, window_seconds=900),
        )

        assert result.allowed is True
        assert result.limit == 5
        assert result.remaining == 4

    async def test_all_keys_are_created(self) -> None:
        limiter, client = _make_limiter()

        _ = await limiter.acquire(
            "login",
            _check("origin", "1.2.3.4", limit=20, window_seconds=300),
            _check("account", "user", limit=10, window_seconds=900),
            _check("pair", "1.2.3.4\x00user", limit=5, window_seconds=900),
        )

        assert client.keys() == {
            f"rate-limit:login:origin:{_digest('1.2.3.4')}",
            f"rate-limit:login:account:{_digest('user')}",
            f"rate-limit:login:pair:{_digest('1.2.3.4\x00user')}",
        }

    async def test_all_checks_use_single_pipeline(self) -> None:
        client = _CountingRedisClient()
        limiter = RedisRateLimiter(cast(AsyncRedis, client), key_secret=_KEY_SECRET)

        _ = await limiter.acquire(
            "login",
            _check("origin", "1.2.3.4"),
            _check("account", "user"),
            _check("pair", "1.2.3.4\x00user"),
        )

        assert client.pipeline_calls == 1

    async def test_denial_in_any_check_denies_batch(self) -> None:
        limiter, _ = _make_limiter()
        checks = (
            _check("origin", "1.2.3.4", limit=20, window_seconds=300),
            _check("account", "user", limit=1, window_seconds=900),
        )

        first = await limiter.acquire("login", *checks)
        second = await limiter.acquire("login", *checks)

        assert first.allowed is True
        assert second.allowed is False

    async def test_denied_check_with_longest_retry_after_controls(self) -> None:
        limiter, _ = _make_limiter()
        checks = (
            _check("origin", "1.2.3.4", limit=1, window_seconds=300),
            _check("account", "user", limit=1, window_seconds=900),
        )

        _ = await limiter.acquire("login", *checks)
        result = await limiter.acquire("login", *checks)

        assert result.allowed is False
        assert result.retry_after > 300
        assert result.limit == 1
        assert result.remaining == 0

    async def test_denied_tie_prefers_first_check(self) -> None:
        limiter, _ = _make_limiter()
        checks = (
            _check("origin", "1.2.3.4", limit=1, window_seconds=300),
            _check("account", "user", limit=2, window_seconds=300),
        )

        _ = await limiter.acquire("login", *checks)
        _ = await limiter.acquire("login", *checks)
        result = await limiter.acquire("login", *checks)

        assert result.allowed is False
        assert result.limit == 1
        assert result.remaining == 0

    async def test_most_restrictive_allowed_check_controls(self) -> None:
        limiter, _ = _make_limiter()

        result = await limiter.acquire(
            "login",
            _check("origin", "1.2.3.4", limit=20, window_seconds=300),
            _check("account", "user", limit=5, window_seconds=900),
        )

        assert result.allowed is True
        assert result.limit == 5
        assert result.remaining == 4
        assert result.retry_after == 0

    async def test_allowed_tie_prefers_longer_reset(self) -> None:
        limiter, _ = _make_limiter()

        result = await limiter.acquire(
            "login",
            _check("origin", "1.2.3.4", limit=5, window_seconds=300),
            _check("account", "user", limit=5, window_seconds=900),
        )

        assert result.reset_after == 900

    async def test_counters_increment_even_when_batch_denied(self) -> None:
        limiter, _ = _make_limiter()
        checks = (
            _check("origin", "1.2.3.4", limit=20, window_seconds=300),
            _check("account", "user", limit=1, window_seconds=900),
        )

        _ = await limiter.acquire("login", *checks)
        denied = await limiter.acquire("login", *checks)

        origin = await limiter.acquire(
            "login", _check("origin", "1.2.3.4", limit=20, window_seconds=300)
        )

        assert denied.allowed is False
        assert origin.remaining == 17

    async def test_single_acquire_shares_counter_with_batch(self) -> None:
        limiter, _ = _make_limiter()
        checks = (_check("account", "user", limit=2, window_seconds=900),)

        _ = await limiter.acquire(
            "login", _check("account", "user", limit=2, window_seconds=900)
        )
        result = await limiter.acquire("login", *checks)

        assert result.allowed is True
        assert result.remaining == 0

    async def test_same_subject_in_different_scopes_is_allowed(self) -> None:
        limiter, client = _make_limiter()

        result = await limiter.acquire(
            "login", _check("origin", "1.2.3.4"), _check("account", "1.2.3.4")
        )

        assert result.allowed is True
        assert len(client.keys()) == 2

    async def test_rejects_empty_batch(self) -> None:
        limiter, _ = _make_limiter()

        with pytest.raises(InvalidRateLimitParametersError):
            _ = await limiter.acquire("login")

    async def test_rejects_duplicate_keys(self) -> None:
        limiter, client = _make_limiter()

        with pytest.raises(InvalidRateLimitParametersError):
            _ = await limiter.acquire(
                "login", _check("account", "user"), _check("account", "  user  ")
            )

        assert client.keys() == set()

    async def test_rejects_malformed_operation(self) -> None:
        limiter, _ = _make_limiter()

        with pytest.raises(InvalidRateLimitParametersError):
            _ = await limiter.acquire("Login", _check("origin", "1.2.3.4"))

    @pytest.mark.parametrize(
        "check",
        [
            RateLimitCheck(
                scope="origin",
                subject="1.2.3.4",
                limit=0,
                window_seconds=_WINDOW_SECONDS,
            ),
            RateLimitCheck(
                scope="origin",
                subject="1.2.3.4",
                limit=_LIMIT,
                window_seconds=0,
            ),
            RateLimitCheck(
                scope="Origin",
                subject="1.2.3.4",
                limit=_LIMIT,
                window_seconds=_WINDOW_SECONDS,
            ),
            RateLimitCheck(
                scope="origin",
                subject="",
                limit=_LIMIT,
                window_seconds=_WINDOW_SECONDS,
            ),
        ],
        ids=["limit", "window", "scope", "subject"],
    )
    async def test_rejects_invalid_check(self, check: RateLimitCheck) -> None:
        limiter, client = _make_limiter()

        with pytest.raises(InvalidRateLimitParametersError):
            _ = await limiter.acquire("login", _check("account", "user"), check)

        assert client.keys() == set()


class TestRedisRateLimiterInvalidParameters:
    """Проверка аргументов ограничения."""

    @pytest.mark.parametrize("limit", [0, -1])
    async def test_rejects_non_positive_limit(self, limit: int) -> None:
        limiter, _ = _make_limiter()

        with pytest.raises(InvalidRateLimitParametersError):
            _ = await limiter.acquire(
                "email-verify",
                _check(
                    "default",
                    "subject@example.com",
                    limit=limit,
                    window_seconds=_WINDOW_SECONDS,
                ),
            )

    @pytest.mark.parametrize("window", [0, -1])
    async def test_rejects_non_positive_window(self, window: int) -> None:
        limiter, _ = _make_limiter()

        with pytest.raises(InvalidRateLimitParametersError):
            _ = await limiter.acquire(
                "email-verify",
                _check(
                    "default",
                    "subject@example.com",
                    limit=_LIMIT,
                    window_seconds=window,
                ),
            )


class TestRedisRateLimiterLimitOne:
    """Поведение при единичном лимите."""

    async def test_single_request_then_denied(self) -> None:
        limiter, _ = _make_limiter()

        first = await limiter.acquire(
            "email-verify",
            _check(
                "default",
                "subject@example.com",
                limit=1,
                window_seconds=_WINDOW_SECONDS,
            ),
        )
        second = await limiter.acquire(
            "email-verify",
            _check(
                "default",
                "subject@example.com",
                limit=1,
                window_seconds=_WINDOW_SECONDS,
            ),
        )

        assert first.allowed is True
        assert second.allowed is False


class TestRedisRateLimiterStorageUnavailable:
    """Поведение при недоступности хранилища счётчиков."""

    @pytest.mark.parametrize(
        "error",
        [
            RedisConnectionError("Connection refused."),
            RedisTimeoutError("Timeout reading from Redis."),
        ],
        ids=["connection", "timeout"],
    )
    async def test_transport_error_becomes_storage_unavailable(
        self, error: Exception
    ) -> None:
        client = FailingRedisClient(error)
        limiter = RedisRateLimiter(cast(AsyncRedis, client), key_secret=_KEY_SECRET)

        with pytest.raises(StorageUnavailableError) as exc_info:
            _ = await limiter.acquire(
                "email-verify",
                _check(
                    "default",
                    "subject@example.com",
                    limit=_LIMIT,
                    window_seconds=_WINDOW_SECONDS,
                ),
            )

        assert exc_info.value.__cause__ is error

    @pytest.mark.parametrize(
        "error",
        [
            RedisResponseError("WRONGTYPE Operation against a key."),
            RedisDataError("Invalid argument type."),
        ],
        ids=["response", "data"],
    )
    async def test_non_transport_error_propagates_unchanged(
        self, error: Exception
    ) -> None:
        client = FailingRedisClient(error)
        limiter = RedisRateLimiter(cast(AsyncRedis, client), key_secret=_KEY_SECRET)

        with pytest.raises(type(error)) as exc_info:
            _ = await limiter.acquire(
                "email-verify",
                _check(
                    "default",
                    "subject@example.com",
                    limit=_LIMIT,
                    window_seconds=_WINDOW_SECONDS,
                ),
            )

        assert exc_info.value is error

    @pytest.mark.parametrize(
        "error",
        [
            RedisConnectionError("Connection refused."),
            RedisTimeoutError("Timeout reading from Redis."),
        ],
        ids=["connection", "timeout"],
    )
    async def test_batch_transport_error_becomes_storage_unavailable(
        self, error: Exception
    ) -> None:
        client = FailingRedisClient(error)
        limiter = RedisRateLimiter(cast(AsyncRedis, client), key_secret=_KEY_SECRET)

        with pytest.raises(StorageUnavailableError) as exc_info:
            _ = await limiter.acquire("login", _check("origin", "1.2.3.4"))

        assert exc_info.value.__cause__ is error

    @pytest.mark.parametrize(
        "error",
        [
            RedisResponseError("WRONGTYPE Operation against a key."),
            RedisDataError("Invalid argument type."),
        ],
        ids=["response", "data"],
    )
    async def test_batch_non_transport_error_propagates_unchanged(
        self, error: Exception
    ) -> None:
        client = FailingRedisClient(error)
        limiter = RedisRateLimiter(cast(AsyncRedis, client), key_secret=_KEY_SECRET)

        with pytest.raises(type(error)) as exc_info:
            _ = await limiter.acquire("login", _check("origin", "1.2.3.4"))

        assert exc_info.value is error
