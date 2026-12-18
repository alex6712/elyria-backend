"""Unit-тесты обязательной области доступа в JWT-токенах."""

from datetime import UTC, datetime, timedelta
from uuid import uuid4

import jwt
import pytest
from cryptography.hazmat.primitives.asymmetric.ed25519 import (
    Ed25519PrivateKey,
    Ed25519PublicKey,
)

from src.shared.application.dto import AccessScope, TokenClaims
from src.shared.application.exceptions import TokenInvalidError
from src.shared.infrastructure.adapters.security import JwtTokenVerifier
from src.users.infrastructure.adapters.security import JwtTokenIssuer

_ISSUER = "https://api.elyria.ru"
_ALGORITHM = "EdDSA"


def _make_key_pair() -> tuple[Ed25519PrivateKey, Ed25519PublicKey]:
    private_key = Ed25519PrivateKey.generate()
    return private_key, private_key.public_key()


def _make_claims(scope: AccessScope) -> TokenClaims:
    now = datetime.now(UTC)
    return TokenClaims(
        user_id=uuid4(),
        expires_at=now + timedelta(minutes=15),
        issued_at=now,
        token_id=uuid4(),
        session_id=uuid4(),
        scope=scope,
    )


class TestJwtTokenScope:
    """Область доступа в JWT-утверждениях."""

    @pytest.mark.parametrize("scope", [AccessScope.FULL, AccessScope.LIMITED])
    def test_issues_and_verifies_scope(self, scope: AccessScope) -> None:
        private_key, public_key = _make_key_pair()
        issuer = JwtTokenIssuer(
            issuer=_ISSUER, private_key=private_key, algorithm=_ALGORITHM
        )
        verifier = JwtTokenVerifier(
            issuer=_ISSUER, public_key=public_key, algorithm=_ALGORITHM
        )
        claims = _make_claims(scope)

        token = issuer.issue(claims)
        verified = verifier.verify(token)

        assert verified.scope is scope
        assert verified.user_id == claims.user_id

    def test_rejects_token_without_scope(self) -> None:
        private_key, public_key = _make_key_pair()
        verifier = JwtTokenVerifier(
            issuer=_ISSUER, public_key=public_key, algorithm=_ALGORITHM
        )
        now = datetime.now(UTC)
        token = jwt.encode(
            {
                "iss": _ISSUER,
                "sub": str(uuid4()),
                "exp": int((now + timedelta(minutes=15)).timestamp()),
                "iat": int(now.timestamp()),
                "jti": str(uuid4()),
                "sid": str(uuid4()),
            },
            private_key,
            algorithm=_ALGORITHM,
        )

        with pytest.raises(TokenInvalidError):
            _ = verifier.verify(token)

    def test_rejects_token_with_invalid_scope(self) -> None:
        private_key, public_key = _make_key_pair()
        verifier = JwtTokenVerifier(
            issuer=_ISSUER, public_key=public_key, algorithm=_ALGORITHM
        )
        now = datetime.now(UTC)
        token = jwt.encode(
            {
                "iss": _ISSUER,
                "sub": str(uuid4()),
                "exp": int((now + timedelta(minutes=15)).timestamp()),
                "iat": int(now.timestamp()),
                "jti": str(uuid4()),
                "sid": str(uuid4()),
                "scope": "admin",
            },
            private_key,
            algorithm=_ALGORITHM,
        )

        with pytest.raises(TokenInvalidError):
            _ = verifier.verify(token)
