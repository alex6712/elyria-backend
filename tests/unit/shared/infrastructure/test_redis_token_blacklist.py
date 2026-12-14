"""Unit-тесты ``RedisTokenBlacklist``."""

from datetime import UTC, datetime, timedelta
from typing import cast
from uuid import uuid4

import pytest
from redis.asyncio import Redis as AsyncRedis
from redis.exceptions import ConnectionError as RedisConnectionError
from redis.exceptions import DataError as RedisDataError
from redis.exceptions import ResponseError as RedisResponseError
from redis.exceptions import TimeoutError as RedisTimeoutError

from src.shared.application.exceptions import StorageUnavailableError
from src.shared.infrastructure.adapters.persistence import RedisTokenBlacklist
from tests.fakes.redis import FailingRedisClient


def _future_expiry() -> datetime:
    """Вернуть момент времени в будущем для отзыва токена."""
    return datetime.now(UTC) + timedelta(hours=1)


def _make_failing_blacklist(error: Exception) -> RedisTokenBlacklist:
    """Создать хранилище на клиенте, любое обращение которого падает."""
    client = FailingRedisClient(error)
    return RedisTokenBlacklist(cast(AsyncRedis, client))


class TestRedisTokenBlacklistStorageUnavailable:
    """Поведение при недоступности хранилища отозванных токенов."""

    @pytest.mark.parametrize(
        "error",
        [
            RedisConnectionError("Connection refused."),
            RedisTimeoutError("Timeout reading from Redis."),
        ],
        ids=["connection", "timeout"],
    )
    async def test_revoke_transport_error_becomes_storage_unavailable(
        self, error: Exception
    ) -> None:
        blacklist = _make_failing_blacklist(error)

        with pytest.raises(StorageUnavailableError) as exc_info:
            await blacklist.revoke(uuid4(), _future_expiry())

        assert exc_info.value.__cause__ is error

    @pytest.mark.parametrize(
        "error",
        [
            RedisConnectionError("Connection refused."),
            RedisTimeoutError("Timeout reading from Redis."),
        ],
        ids=["connection", "timeout"],
    )
    async def test_is_revoked_transport_error_becomes_storage_unavailable(
        self, error: Exception
    ) -> None:
        blacklist = _make_failing_blacklist(error)

        with pytest.raises(StorageUnavailableError) as exc_info:
            _ = await blacklist.is_revoked(uuid4())

        assert exc_info.value.__cause__ is error

    async def test_revoke_skips_storage_for_expired_token(self) -> None:
        error = RedisConnectionError("Connection refused.")
        blacklist = _make_failing_blacklist(error)

        await blacklist.revoke(uuid4(), datetime.now(UTC) - timedelta(seconds=1))

    @pytest.mark.parametrize(
        "error",
        [
            RedisResponseError("WRONGTYPE Operation against a key."),
            RedisDataError("Invalid argument type."),
        ],
        ids=["response", "data"],
    )
    async def test_revoke_non_transport_error_propagates_unchanged(
        self, error: Exception
    ) -> None:
        blacklist = _make_failing_blacklist(error)

        with pytest.raises(type(error)) as exc_info:
            await blacklist.revoke(uuid4(), _future_expiry())

        assert exc_info.value is error

    @pytest.mark.parametrize(
        "error",
        [
            RedisResponseError("WRONGTYPE Operation against a key."),
            RedisDataError("Invalid argument type."),
        ],
        ids=["response", "data"],
    )
    async def test_is_revoked_non_transport_error_propagates_unchanged(
        self, error: Exception
    ) -> None:
        blacklist = _make_failing_blacklist(error)

        with pytest.raises(type(error)) as exc_info:
            _ = await blacklist.is_revoked(uuid4())

        assert exc_info.value is error
