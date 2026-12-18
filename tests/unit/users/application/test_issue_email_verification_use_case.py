"""Unit-тесты ``IssueEmailVerificationCommandHandler``."""

import hashlib
from datetime import UTC, datetime, timedelta
from typing import override
from uuid import UUID, uuid4

import pytest

from src.shared.application.dto import (
    AccessScope,
    RateLimitCheck,
    RateLimitDecision,
    TokenClaims,
)
from src.shared.application.exceptions import (
    RateLimitExceededError,
    StorageUnavailableError,
    TokenRevokedError,
)
from src.users.application.dto.commands import IssueEmailVerificationCommand
from src.users.application.exceptions import IdentityNotFoundError
from src.users.application.handlers.command.issue_email_verification import (
    IssueEmailVerificationCommandHandler,
)
from src.users.domain.entities import Identity, VerificationToken
from src.users.domain.exceptions import (
    ActiveVerificationTokenExistsError,
    InactiveUserError,
)
from src.users.domain.value_objects import (
    Email,
    Password,
    Username,
    VerificationTokenPurpose,
)
from tests.fakes.delivery import FakeEmailVerificationDelivery
from tests.fakes.identity_uow import FakeUsersUnitOfWork
from tests.fakes.rate_limiter import FakeRateLimiter
from tests.fakes.security import (
    FakeTokenBlacklist,
    FakeTokenVerifier,
    FakeVerificationTokenGenerator,
)

_DEFAULT_USERNAME = Username("john_doe")
_DEFAULT_EMAIL = Email("john@example.com")
_DEFAULT_PASSWORD = Password("correct horse battery staple")
_ORIGIN = "203.0.113.10"

_RATE_LIMIT = 5
_RATE_WINDOW_SECONDS = 900
_TOKEN_LIFETIME_HOURS = 24


class _OpaqueTokenHasher:
    """Хешер, не содержащий исходный токен в результате."""

    def hash(self, token_str: str) -> str:
        return hashlib.sha256(token_str.encode()).hexdigest()


class _UnavailableRateLimiter(FakeRateLimiter):
    """Фейк ограничителя, имитирующий недоступность хранилища."""

    @override
    async def acquire(
        self,
        operation: str,
        *checks: RateLimitCheck,
    ) -> RateLimitDecision:
        _ = (operation, checks)
        raise StorageUnavailableError("Rate limit storage is unavailable.")


class _CommitAwareDelivery(FakeEmailVerificationDelivery):
    """Фейк доставки, фиксирующий число commit на момент вызова."""

    def __init__(self, uow: FakeUsersUnitOfWork) -> None:
        super().__init__()
        self._uow = uow
        self.commit_counts: list[int] = []

    @override
    async def deliver(self, *, email: Email, token: str) -> None:
        self.commit_counts.append(self._uow.commit_count)
        await super().deliver(email=email, token=token)


class _FailingDelivery(FakeEmailVerificationDelivery):
    """Фейк доставки, завершающийся ошибкой."""

    @override
    async def deliver(self, *, email: Email, token: str) -> None:
        _ = (email, token)
        raise RuntimeError("Delivery failed.")


async def _seed_identity(
    uow: FakeUsersUnitOfWork,
    *,
    email_verified: bool = False,
    is_active: bool = True,
) -> Identity:
    identity = Identity.register(
        username=_DEFAULT_USERNAME,
        password_hash="hash:secret",
        email=_DEFAULT_EMAIL,
    )
    if email_verified:
        identity.verify_email()
    if not is_active:
        identity.deactivate()
    await uow.identities.add(identity)
    return identity


def _make_claims(
    identity_id: UUID,
    *,
    scope: AccessScope = AccessScope.LIMITED,
) -> TokenClaims:
    now = datetime.now(UTC)
    return TokenClaims(
        user_id=identity_id,
        expires_at=now + timedelta(minutes=15),
        issued_at=now,
        token_id=uuid4(),
        session_id=uuid4(),
        scope=scope,
    )


def _build_handler(
    *,
    uow: FakeUsersUnitOfWork,
    verifier: FakeTokenVerifier,
    rate_limiter: FakeRateLimiter | None = None,
    blacklist: FakeTokenBlacklist | None = None,
    generator: FakeVerificationTokenGenerator | None = None,
    delivery: FakeEmailVerificationDelivery | None = None,
) -> IssueEmailVerificationCommandHandler:
    return IssueEmailVerificationCommandHandler(
        uow=uow,
        rate_limiter=rate_limiter or FakeRateLimiter(),
        token_verifier=verifier,
        token_blacklist=blacklist or FakeTokenBlacklist(),
        token_hasher=_OpaqueTokenHasher(),
        token_generator=generator or FakeVerificationTokenGenerator(),
        delivery=delivery or FakeEmailVerificationDelivery(),
        rate_limit=_RATE_LIMIT,
        rate_window_seconds=_RATE_WINDOW_SECONDS,
        verification_token_lifetime_hours=_TOKEN_LIFETIME_HOURS,
    )


def _make_command(access_token: str = "access-token") -> IssueEmailVerificationCommand:
    return IssueEmailVerificationCommand(
        access_token=access_token,
        origin=_ORIGIN,
    )


class TestIssueEmailVerificationSuccess:
    """Успешный выпуск токена подтверждения."""

    async def test_issues_hashed_token_and_delivers_open_value(self) -> None:
        uow = FakeUsersUnitOfWork()
        identity = await _seed_identity(uow)
        claims = _make_claims(identity.id)
        generator = FakeVerificationTokenGenerator()
        delivery = _CommitAwareDelivery(uow)
        rate_limiter = FakeRateLimiter()
        handler = _build_handler(
            uow=uow,
            verifier=FakeTokenVerifier(claims),
            rate_limiter=rate_limiter,
            generator=generator,
            delivery=delivery,
        )

        result = await handler.execute(_make_command())

        assert result.limit == _RATE_LIMIT
        assert result.remaining == _RATE_LIMIT - 1
        assert len(uow.verification_tokens.added) == 1
        stored = uow.verification_tokens.added[0]
        assert stored.identity_id == identity.id
        assert stored.purpose is VerificationTokenPurpose.EMAIL_VERIFICATION
        assert stored.token_hash == hashlib.sha256(b"verification-token-1").hexdigest()
        assert stored.token_hash != "verification-token-1"
        assert stored.expires_at == stored.created_at + timedelta(
            hours=_TOKEN_LIFETIME_HOURS
        )
        assert delivery.delivered == [(_DEFAULT_EMAIL, "verification-token-1")]
        assert delivery.commit_counts == [uow.commit_count]
        assert uow.commit_count >= 2
        assert uow.rollback_count == 0

    async def test_rate_limit_checks_email_then_origin(self) -> None:
        uow = FakeUsersUnitOfWork()
        identity = await _seed_identity(uow)
        rate_limiter = FakeRateLimiter()
        handler = _build_handler(
            uow=uow,
            verifier=FakeTokenVerifier(_make_claims(identity.id)),
            rate_limiter=rate_limiter,
        )

        _ = await handler.execute(_make_command())

        [checks] = rate_limiter.check_calls
        assert [
            (check.scope, check.subject, check.limit, check.window_seconds)
            for check in checks
        ] == [
            (
                "email",
                _DEFAULT_EMAIL.value,
                _RATE_LIMIT,
                _RATE_WINDOW_SECONDS,
            ),
            (
                "origin",
                _ORIGIN,
                _RATE_LIMIT,
                _RATE_WINDOW_SECONDS,
            ),
        ]

    async def test_replaces_previous_active_token(self) -> None:
        uow = FakeUsersUnitOfWork()
        identity = await _seed_identity(uow)
        now = datetime.now(UTC)
        previous = VerificationToken.issue(
            id=uuid4(),
            identity_id=identity.id,
            token_hash="previous-hash",
            purpose=VerificationTokenPurpose.EMAIL_VERIFICATION,
            expires_at=now + timedelta(hours=1),
            now=now,
        )
        await uow.verification_tokens.add(previous)
        handler = _build_handler(
            uow=uow,
            verifier=FakeTokenVerifier(_make_claims(identity.id)),
        )

        _ = await handler.execute(_make_command())

        stored_previous = await uow.verification_tokens.get_by_token_hash(
            "previous-hash"
        )
        assert stored_previous is not None
        assert stored_previous.used_at is not None
        assert len(uow.verification_tokens.added) == 2

    async def test_accepts_full_scope_access_token(self) -> None:
        uow = FakeUsersUnitOfWork()
        identity = await _seed_identity(uow)
        handler = _build_handler(
            uow=uow,
            verifier=FakeTokenVerifier(
                _make_claims(identity.id, scope=AccessScope.FULL)
            ),
        )

        _ = await handler.execute(_make_command())

        assert len(uow.verification_tokens.added) == 1

    async def test_already_verified_is_idempotent_without_token_or_delivery(
        self,
    ) -> None:
        uow = FakeUsersUnitOfWork()
        identity = await _seed_identity(uow, email_verified=True)
        generator = FakeVerificationTokenGenerator()
        delivery = FakeEmailVerificationDelivery()
        handler = _build_handler(
            uow=uow,
            verifier=FakeTokenVerifier(_make_claims(identity.id)),
            generator=generator,
            delivery=delivery,
        )

        result = await handler.execute(_make_command())

        assert result.limit == _RATE_LIMIT
        assert result.remaining == _RATE_LIMIT - 1
        assert generator.generated_count == 0
        assert uow.verification_tokens.added == []
        assert delivery.delivered == []

    async def test_retries_once_on_active_token_conflict(self) -> None:
        uow = FakeUsersUnitOfWork()
        identity = await _seed_identity(uow)
        uow.verification_tokens.conflicts_to_raise = 1
        generator = FakeVerificationTokenGenerator()
        delivery = FakeEmailVerificationDelivery()
        handler = _build_handler(
            uow=uow,
            verifier=FakeTokenVerifier(_make_claims(identity.id)),
            generator=generator,
            delivery=delivery,
        )

        _ = await handler.execute(_make_command())

        assert generator.generated_count == 2
        assert len(uow.verification_tokens.added) == 1
        assert delivery.delivered == [(_DEFAULT_EMAIL, "verification-token-2")]
        assert uow.rollback_count == 1


class TestIssueEmailVerificationFailures:
    """Ошибки выпуска токена подтверждения."""

    async def test_rate_limit_exceeded_does_not_issue_or_deliver(self) -> None:
        uow = FakeUsersUnitOfWork()
        identity = await _seed_identity(uow)
        generator = FakeVerificationTokenGenerator()
        delivery = FakeEmailVerificationDelivery()
        handler = _build_handler(
            uow=uow,
            verifier=FakeTokenVerifier(_make_claims(identity.id)),
            rate_limiter=FakeRateLimiter(is_allowed_result=False),
            generator=generator,
            delivery=delivery,
        )

        with pytest.raises(RateLimitExceededError) as error:
            _ = await handler.execute(_make_command())

        assert error.value.limit == _RATE_LIMIT
        assert error.value.remaining == 0
        assert generator.generated_count == 0
        assert uow.verification_tokens.added == []
        assert delivery.delivered == []

    async def test_storage_unavailable_propagates_without_issue(self) -> None:
        uow = FakeUsersUnitOfWork()
        identity = await _seed_identity(uow)
        delivery = FakeEmailVerificationDelivery()
        handler = _build_handler(
            uow=uow,
            verifier=FakeTokenVerifier(_make_claims(identity.id)),
            rate_limiter=_UnavailableRateLimiter(),
            delivery=delivery,
        )

        with pytest.raises(StorageUnavailableError):
            _ = await handler.execute(_make_command())

        assert uow.verification_tokens.added == []
        assert delivery.delivered == []

    async def test_revoked_access_token_rejected_before_uow(self) -> None:
        uow = FakeUsersUnitOfWork()
        identity = await _seed_identity(uow)
        claims = _make_claims(identity.id)
        blacklist = FakeTokenBlacklist()
        await blacklist.revoke(claims.token_id, claims.expires_at)
        generator = FakeVerificationTokenGenerator()
        handler = _build_handler(
            uow=uow,
            verifier=FakeTokenVerifier(claims),
            blacklist=blacklist,
            generator=generator,
        )

        with pytest.raises(TokenRevokedError):
            _ = await handler.execute(_make_command())

        assert uow.commit_count == 0
        assert generator.generated_count == 0

    async def test_unknown_identity_raises(self) -> None:
        uow = FakeUsersUnitOfWork()
        handler = _build_handler(
            uow=uow,
            verifier=FakeTokenVerifier(_make_claims(uuid4())),
        )

        with pytest.raises(IdentityNotFoundError):
            _ = await handler.execute(_make_command())

        assert uow.verification_tokens.added == []

    async def test_inactive_identity_raises(self) -> None:
        uow = FakeUsersUnitOfWork()
        identity = await _seed_identity(uow, is_active=False)
        delivery = FakeEmailVerificationDelivery()
        handler = _build_handler(
            uow=uow,
            verifier=FakeTokenVerifier(_make_claims(identity.id)),
            delivery=delivery,
        )

        with pytest.raises(InactiveUserError):
            _ = await handler.execute(_make_command())

        assert uow.verification_tokens.added == []
        assert delivery.delivered == []

    async def test_second_conflict_propagates(self) -> None:
        uow = FakeUsersUnitOfWork()
        identity = await _seed_identity(uow)
        uow.verification_tokens.conflicts_to_raise = 2
        delivery = FakeEmailVerificationDelivery()
        handler = _build_handler(
            uow=uow,
            verifier=FakeTokenVerifier(_make_claims(identity.id)),
            delivery=delivery,
        )

        with pytest.raises(ActiveVerificationTokenExistsError):
            _ = await handler.execute(_make_command())

        assert uow.verification_tokens.added == []
        assert delivery.delivered == []

    async def test_delivery_failure_does_not_rollback_issued_token(self) -> None:
        uow = FakeUsersUnitOfWork()
        identity = await _seed_identity(uow)
        handler = _build_handler(
            uow=uow,
            verifier=FakeTokenVerifier(_make_claims(identity.id)),
            delivery=_FailingDelivery(),
        )

        with pytest.raises(RuntimeError):
            _ = await handler.execute(_make_command())

        assert len(uow.verification_tokens.added) == 1
        assert uow.rollback_count == 0
