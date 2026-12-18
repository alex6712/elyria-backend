"""Unit-тесты ``RefreshSessionCommandHandler`` в части области доступа."""

from datetime import UTC, datetime, timedelta
from uuid import uuid4

from src.shared.application.dto import AccessScope, TokenClaims
from src.users.application.dto.commands import RefreshSessionCommand
from src.users.application.handlers.command.refresh_session import (
    RefreshSessionCommandHandler,
)
from src.users.domain.entities import Identity, Session
from src.users.domain.value_objects import Email, Username
from tests.fakes.identity_uow import FakeUsersUnitOfWork
from tests.fakes.security import (
    FakeTokenHasher,
    FakeTokenIssuer,
    FakeTokenVerifier,
)

_REFRESH_TOKEN = "refresh-token"


async def _seed_session(
    uow: FakeUsersUnitOfWork,
    *,
    email_verified: bool,
) -> tuple[Identity, TokenClaims]:
    identity = Identity.register(
        username=Username("john_doe"),
        password_hash="hash:secret",
        email=Email("john@example.com"),
    )
    if email_verified:
        identity.verify_email()
    await uow.identities.add(identity)

    token_hasher = FakeTokenHasher()
    now = datetime.now(UTC)
    expires_at = now + timedelta(days=30)
    session = Session.issue(
        id=uuid4(),
        identity_id=identity.id,
        session_secret=token_hasher.hash(_REFRESH_TOKEN),
        expires_at=expires_at,
        now=now,
    )
    await uow.sessions.add(session)

    claims = TokenClaims(
        user_id=identity.id,
        expires_at=expires_at,
        issued_at=now,
        token_id=uuid4(),
        session_id=session.id,
        scope=AccessScope.LIMITED,
    )
    return identity, claims


def _build_handler(
    *,
    uow: FakeUsersUnitOfWork,
    claims: TokenClaims,
    token_issuer: FakeTokenIssuer,
) -> RefreshSessionCommandHandler:
    return RefreshSessionCommandHandler(
        uow=uow,
        token_issuer=token_issuer,
        token_verifier=FakeTokenVerifier(claims),
        token_hasher=FakeTokenHasher(),
        at_lifetime_minutes=15,
        rt_lifetime_days=30,
    )


class TestRefreshSessionScope:
    """Область доступа, выпускаемая при обновлении сессии."""

    async def test_issues_limited_scope_for_unverified_identity(self) -> None:
        uow = FakeUsersUnitOfWork()
        _, claims = await _seed_session(uow, email_verified=False)
        token_issuer = FakeTokenIssuer()
        handler = _build_handler(uow=uow, claims=claims, token_issuer=token_issuer)

        _ = await handler.execute(RefreshSessionCommand(refresh_token=_REFRESH_TOKEN))

        assert [issued.scope for issued in token_issuer.issued] == [
            AccessScope.LIMITED,
            AccessScope.LIMITED,
        ]

    async def test_issues_full_scope_after_email_verification(self) -> None:
        uow = FakeUsersUnitOfWork()
        _, claims = await _seed_session(uow, email_verified=True)
        token_issuer = FakeTokenIssuer()
        handler = _build_handler(uow=uow, claims=claims, token_issuer=token_issuer)

        _ = await handler.execute(RefreshSessionCommand(refresh_token=_REFRESH_TOKEN))

        assert [issued.scope for issued in token_issuer.issued] == [
            AccessScope.FULL,
            AccessScope.FULL,
        ]
