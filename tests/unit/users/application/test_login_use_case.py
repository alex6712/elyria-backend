"""Unit-тесты ``LoginCommandHandler``."""

from typing import override

import pytest

from src.shared.application.dto import (
    AccessScope,
    RateLimitCheck,
    RateLimitDecision,
)
from src.shared.application.exceptions import (
    RateLimitExceededError,
    StorageUnavailableError,
)
from src.users.application.dto.commands import LoginCommand
from src.users.application.exceptions import IncorrectUsernameOrPasswordError
from src.users.application.handlers.command.login import LoginCommandHandler
from src.users.domain.entities import Identity
from src.users.domain.value_objects import Email, Password, Username
from tests.fakes.identity_uow import FakeUsersUnitOfWork
from tests.fakes.rate_limiter import FakeRateLimiter
from tests.fakes.security import (
    FakePasswordHasher,
    FakeTokenHasher,
    FakeTokenIssuer,
)

_VALID_PASSWORD = "correct horse battery staple"
_ORIGIN = "203.0.113.10"
_DEFAULT_USERNAME = Username("john_doe")
_DEFAULT_EMAIL = Email("john@example.com")
_DEFAULT_PASSWORD = Password(_VALID_PASSWORD)

_ORIGIN_RATE_LIMIT = 20
_ORIGIN_RATE_WINDOW_SECONDS = 300
_ACCOUNT_RATE_LIMIT = 10
_ACCOUNT_RATE_WINDOW_SECONDS = 900
_PAIR_RATE_LIMIT = 5
_PAIR_RATE_WINDOW_SECONDS = 900


class _UnavailableRateLimiter(FakeRateLimiter):
    """Фейк ограничителя, имитирующий недоступность хранилища."""

    @override
    async def acquire(
        self,
        operation: str,
        *checks: RateLimitCheck,
    ) -> RateLimitDecision:
        raise StorageUnavailableError("Rate limit storage is unavailable.")


def build_handler(
    *,
    uow: FakeUsersUnitOfWork,
    rate_limiter: FakeRateLimiter,
    password_hasher: FakePasswordHasher | None = None,
    token_issuer: FakeTokenIssuer | None = None,
    token_hasher: FakeTokenHasher | None = None,
) -> LoginCommandHandler:
    """Собрать ``LoginCommandHandler`` с фейками."""
    return LoginCommandHandler(
        uow=uow,
        rate_limiter=rate_limiter,
        password_hasher=password_hasher or FakePasswordHasher(),
        token_issuer=token_issuer or FakeTokenIssuer(),
        token_hasher=token_hasher or FakeTokenHasher(),
        origin_rate_limit=_ORIGIN_RATE_LIMIT,
        origin_rate_window_seconds=_ORIGIN_RATE_WINDOW_SECONDS,
        account_rate_limit=_ACCOUNT_RATE_LIMIT,
        account_rate_window_seconds=_ACCOUNT_RATE_WINDOW_SECONDS,
        pair_rate_limit=_PAIR_RATE_LIMIT,
        pair_rate_window_seconds=_PAIR_RATE_WINDOW_SECONDS,
        at_lifetime_minutes=15,
        rt_lifetime_days=30,
    )


def make_command(
    *,
    username: Username = _DEFAULT_USERNAME,
    password: Password = _DEFAULT_PASSWORD,
    origin: str = _ORIGIN,
) -> LoginCommand:
    """Создать ``LoginCommand`` с переопределениями."""
    return LoginCommand(username=username, password=password, origin=origin)


async def seed_identity(
    uow: FakeUsersUnitOfWork,
    *,
    username: Username = _DEFAULT_USERNAME,
    password: Password = _DEFAULT_PASSWORD,
    email: Email = _DEFAULT_EMAIL,
    email_verified: bool = False,
) -> Identity:
    """Добавить в Unit of Work активную учётную запись."""
    identity = Identity.register(
        username=username,
        password_hash=f"hash:{password.reveal()}",
        email=email,
    )
    if email_verified:
        identity.verify_email()
    await uow.identities.add(identity)
    return identity


class TestLoginUseCaseSuccess:
    """Успешный вход в систему."""

    async def test_returns_rate_limit_of_most_restrictive_check(self) -> None:
        uow = FakeUsersUnitOfWork()
        _ = await seed_identity(uow)
        handler = build_handler(uow=uow, rate_limiter=FakeRateLimiter())

        result = await handler.execute(make_command())

        assert result.limit == _PAIR_RATE_LIMIT
        assert result.remaining == _PAIR_RATE_LIMIT - 1

    async def test_builds_origin_account_and_pair_checks(self) -> None:
        uow = FakeUsersUnitOfWork()
        _ = await seed_identity(uow)
        rate_limiter = FakeRateLimiter()
        handler = build_handler(uow=uow, rate_limiter=rate_limiter)

        _ = await handler.execute(make_command())

        [checks] = rate_limiter.check_calls
        assert [
            (check.scope, check.subject, check.limit, check.window_seconds)
            for check in checks
        ] == [
            (
                "origin",
                _ORIGIN,
                _ORIGIN_RATE_LIMIT,
                _ORIGIN_RATE_WINDOW_SECONDS,
            ),
            (
                "account",
                _DEFAULT_USERNAME.value,
                _ACCOUNT_RATE_LIMIT,
                _ACCOUNT_RATE_WINDOW_SECONDS,
            ),
            (
                "pair",
                f"{_ORIGIN}\x00{_DEFAULT_USERNAME.value}",
                _PAIR_RATE_LIMIT,
                _PAIR_RATE_WINDOW_SECONDS,
            ),
        ]

    async def test_issues_tokens_and_commits_session(self) -> None:
        uow = FakeUsersUnitOfWork()
        _ = await seed_identity(uow)
        handler = build_handler(uow=uow, rate_limiter=FakeRateLimiter())

        result = await handler.execute(make_command())

        assert result.access_token
        assert result.refresh_token
        assert uow.commit_count == 1
        assert len(uow.sessions.added) == 1

    async def test_issues_limited_scope_for_unverified_identity(self) -> None:
        uow = FakeUsersUnitOfWork()
        _ = await seed_identity(uow, email_verified=False)
        token_issuer = FakeTokenIssuer()
        handler = build_handler(
            uow=uow,
            rate_limiter=FakeRateLimiter(),
            token_issuer=token_issuer,
        )

        _ = await handler.execute(make_command())

        assert [claims.scope for claims in token_issuer.issued] == [
            AccessScope.LIMITED,
            AccessScope.LIMITED,
        ]

    async def test_issues_full_scope_for_verified_identity(self) -> None:
        uow = FakeUsersUnitOfWork()
        _ = await seed_identity(uow, email_verified=True)
        token_issuer = FakeTokenIssuer()
        handler = build_handler(
            uow=uow,
            rate_limiter=FakeRateLimiter(),
            token_issuer=token_issuer,
        )

        _ = await handler.execute(make_command())

        assert [claims.scope for claims in token_issuer.issued] == [
            AccessScope.FULL,
            AccessScope.FULL,
        ]


class TestLoginUseCaseFailures:
    """Ошибки при входе в систему."""

    async def test_denied_login_raises_and_does_not_open_uow(self) -> None:
        uow = FakeUsersUnitOfWork()
        _ = await seed_identity(uow)
        handler = build_handler(
            uow=uow, rate_limiter=FakeRateLimiter(is_allowed_result=False)
        )

        with pytest.raises(RateLimitExceededError) as error:
            _ = await handler.execute(make_command())

        assert error.value.retry_after == 60
        assert error.value.limit == _ORIGIN_RATE_LIMIT
        assert error.value.remaining == 0
        assert uow.commit_count == 0
        assert uow.rollback_count == 0
        assert uow.sessions.added == []

    async def test_storage_unavailable_propagates_and_does_not_open_uow(
        self,
    ) -> None:
        uow = FakeUsersUnitOfWork()
        _ = await seed_identity(uow)
        handler = build_handler(uow=uow, rate_limiter=_UnavailableRateLimiter())

        with pytest.raises(StorageUnavailableError):
            _ = await handler.execute(make_command())

        assert uow.commit_count == 0
        assert uow.rollback_count == 0

    async def test_unknown_user_is_counted_by_rate_limiter(self) -> None:
        uow = FakeUsersUnitOfWork()
        rate_limiter = FakeRateLimiter()
        handler = build_handler(uow=uow, rate_limiter=rate_limiter)

        with pytest.raises(IncorrectUsernameOrPasswordError):
            _ = await handler.execute(make_command())

        assert rate_limiter.calls == [
            _ORIGIN,
            _DEFAULT_USERNAME.value,
            f"{_ORIGIN}\x00{_DEFAULT_USERNAME.value}",
        ]
