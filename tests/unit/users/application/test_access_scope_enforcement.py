"""Unit-тесты проверки области доступа в защищённых сценариях."""

from datetime import UTC, datetime, timedelta
from uuid import uuid4

import pytest

from src.shared.application.dto import AccessScope, TokenClaims
from src.shared.application.exceptions import InsufficientAccessScopeError
from src.users.application.dto.commands import (
    ChangePasswordCommand,
    ChangeProfileCommand,
    LogoutCommand,
)
from src.users.application.dto.queries import GetProfileQuery, SearchUsersQuery
from src.users.application.handlers.command import (
    ChangePasswordCommandHandler,
    ChangeProfileCommandHandler,
    LogoutCommandHandler,
)
from src.users.application.handlers.query import (
    GetProfileQueryHandler,
    SearchUsersQueryHandler,
)
from src.users.domain.value_objects import Password
from tests.fakes.identity_uow import FakeUsersUnitOfWork
from tests.fakes.security import (
    FakeCompromisedPasswordChecker,
    FakePasswordHasher,
    FakeTokenBlacklist,
    FakeTokenVerifier,
)


class _NoopEventDispatcher:
    """Фейк диспетчера событий для защищённых сценариев."""

    async def subscribe(self, event_type: object, handler: object) -> None:
        pass

    async def publish(self, event: object) -> None:
        pass


def _make_limited_claims() -> TokenClaims:
    now = datetime.now(UTC)
    return TokenClaims(
        user_id=uuid4(),
        expires_at=now + timedelta(minutes=15),
        issued_at=now,
        token_id=uuid4(),
        session_id=uuid4(),
        scope=AccessScope.LIMITED,
    )


def _make_dependencies() -> tuple[
    FakeUsersUnitOfWork,
    FakeTokenVerifier,
    FakeTokenBlacklist,
]:
    uow = FakeUsersUnitOfWork()
    verifier = FakeTokenVerifier(_make_limited_claims())
    blacklist = FakeTokenBlacklist()
    return uow, verifier, blacklist


class TestLimitedScopeRejected:
    """Ограниченный токен отклоняется защищёнными сценариями."""

    async def test_change_password_rejects_limited_scope(self) -> None:
        uow, verifier, blacklist = _make_dependencies()
        handler = ChangePasswordCommandHandler(
            uow=uow,
            password_hasher=FakePasswordHasher(),
            compromised_password_checker=FakeCompromisedPasswordChecker(),
            token_verifier=verifier,
            token_blacklist=blacklist,
        )

        with pytest.raises(InsufficientAccessScopeError):
            await handler.execute(
                ChangePasswordCommand(
                    access_token="limited-token",
                    current_password=Password("correct horse battery staple"),
                    new_password=Password("another correct horse battery staple"),
                )
            )

        assert uow.commit_count == 0

    async def test_change_profile_rejects_limited_scope(self) -> None:
        uow, verifier, blacklist = _make_dependencies()
        handler = ChangeProfileCommandHandler(
            uow=uow,
            token_verifier=verifier,
            token_blacklist=blacklist,
            event_dispatcher=_NoopEventDispatcher(),
        )

        with pytest.raises(InsufficientAccessScopeError):
            await handler.execute(ChangeProfileCommand(access_token="limited-token"))

        assert uow.commit_count == 0

    async def test_logout_rejects_limited_scope(self) -> None:
        uow, verifier, blacklist = _make_dependencies()
        handler = LogoutCommandHandler(
            uow=uow,
            token_verifier=verifier,
            token_blacklist=blacklist,
        )

        with pytest.raises(InsufficientAccessScopeError):
            await handler.execute(LogoutCommand(access_token="limited-token"))

        assert uow.commit_count == 0
        assert blacklist.revoked == set()

    async def test_get_profile_rejects_limited_scope(self) -> None:
        uow, verifier, blacklist = _make_dependencies()
        handler = GetProfileQueryHandler(
            uow=uow,
            token_verifier=verifier,
            token_blacklist=blacklist,
        )

        with pytest.raises(InsufficientAccessScopeError):
            _ = await handler.execute(GetProfileQuery(access_token="limited-token"))

        assert uow.commit_count == 0

    async def test_search_users_rejects_limited_scope(self) -> None:
        uow, verifier, blacklist = _make_dependencies()
        handler = SearchUsersQueryHandler(
            uow=uow,
            token_verifier=verifier,
            token_blacklist=blacklist,
        )

        with pytest.raises(InsufficientAccessScopeError):
            _ = await handler.execute(
                SearchUsersQuery(access_token="limited-token", query="john")
            )

        assert uow.commit_count == 0
