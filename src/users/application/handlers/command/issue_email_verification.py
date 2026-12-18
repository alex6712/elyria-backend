from datetime import UTC, datetime, timedelta
from uuid import UUID, uuid4

from src.shared.application.dto import RateLimitCheck
from src.shared.application.exceptions import (
    RateLimitExceededError,
    TokenRevokedError,
)
from src.shared.application.ports.persistence import RateLimiter, TokenBlacklist
from src.shared.application.ports.security import TokenVerifier
from src.users.application.dto.commands import IssueEmailVerificationCommand
from src.users.application.dto.results import IssueEmailVerificationResult
from src.users.application.exceptions import IdentityNotFoundError
from src.users.application.ports import UsersUnitOfWork
from src.users.application.ports.delivery import EmailVerificationDelivery
from src.users.application.ports.security import (
    TokenHasher,
    VerificationTokenGenerator,
)
from src.users.domain.entities import VerificationToken
from src.users.domain.exceptions import (
    ActiveVerificationTokenExistsError,
    InactiveUserError,
)
from src.users.domain.value_objects import VerificationTokenPurpose


class IssueEmailVerificationCommandHandler:
    """Обработчик выпуска и повторной отправки токена подтверждения email.

    Обслуживает как первый выпуск токена после регистрации, так и
    повторную отправку письма. Получает идентификатор учётной записи
    из проверенного access-токена (допускается ограниченная и полная
    область доступа), учитывает запрос ограничителем частоты по email
    и источнику запроса, аннулирует прежние пригодные токены и
    сохраняет новый токен в одной транзакции. При конкурентном
    нарушении частичного уникального индекса транзакция повторяется
    один раз. Открытое значение токена передаётся в порт доставки
    только после успешного commit и не сохраняется в БД.

    Parameters
    ----------
    uow : UsersUnitOfWork
        Единица работы, обеспечивающая атомарный доступ к репозиториям
        учётных записей и токенов подтверждения.
    rate_limiter : RateLimiter
        Ограничитель частоты запросов.
    token_verifier : TokenVerifier
        Сервис проверки подлинности access-токенов и извлечения их
        утверждений.
    token_blacklist : TokenBlacklist
        Хранилище отозванных access-токенов.
    token_hasher : TokenHasher
        Сервис криптографического хеширования сырых токенов.
    token_generator : VerificationTokenGenerator
        Генератор открытого значения токена подтверждения.
    delivery : EmailVerificationDelivery
        Порт доставки письма подтверждения адреса электронной почты.
    rate_limit : int
        Максимальное количество запросов выпуска токена в пределах
        одного окна ограничения для проверок ``email`` и ``origin``.
    rate_window_seconds : int
        Продолжительность окна ограничения частоты запросов выпуска
        токена в секундах.
    verification_token_lifetime_hours : int
        Время жизни выпускаемого токена подтверждения в часах.
    """

    def __init__(
        self,
        uow: UsersUnitOfWork,
        rate_limiter: RateLimiter,
        token_verifier: TokenVerifier,
        token_blacklist: TokenBlacklist,
        token_hasher: TokenHasher,
        token_generator: VerificationTokenGenerator,
        delivery: EmailVerificationDelivery,
        rate_limit: int,
        rate_window_seconds: int,
        verification_token_lifetime_hours: int,
    ) -> None:
        self._uow = uow
        self._rate_limiter = rate_limiter
        self._token_verifier = token_verifier
        self._token_blacklist = token_blacklist
        self._token_hasher = token_hasher
        self._token_generator = token_generator
        self._delivery = delivery
        self._rate_limit = rate_limit
        self._rate_window_seconds = rate_window_seconds
        self._verification_token_lifetime_hours = verification_token_lifetime_hours

    async def execute(
        self, command: IssueEmailVerificationCommand
    ) -> IssueEmailVerificationResult:
        """Выпустить новый токен подтверждения и доставить письмо.

        Проверяет access-токен и его отсутствие в чёрном списке,
        загружает учётную запись для определения адреса электронной
        почты, учитывает запрос ограничителем частоты по проверкам
        ``email`` и ``origin``. Для неактивной учётной записи возбуждает
        ошибку; для уже подтверждённой завершается успешно без выпуска
        нового токена и доставки письма.

        Parameters
        ----------
        command : IssueEmailVerificationCommand
            Данные для выпуска токена: access-токен пользователя
            и источник запроса.

        Returns
        -------
        IssueEmailVerificationResult
            Значения решающей проверки ограничителя частоты.
            Открытое значение токена не возвращается.

        Raises
        ------
        TokenExpiredError
            Если срок действия access-токена истёк.
        TokenSignatureInvalidError
            Если подпись access-токена не прошла проверку.
        TokenInvalidError
            Если в access-токене отсутствуют обязательные утверждения
            либо токен имеет некорректный формат.
        TokenRevokedError
            Если access-токен был отозван и находится в чёрном списке.
        IdentityNotFoundError
            Если учётная запись из токена не найдена.
        RateLimitExceededError
            Если хотя бы одна проверка ограничителя частоты запретила
            выпуск токена.
        StorageUnavailableError
            Если хранилище счётчиков ограничителя или чёрного списка
            недоступно.
        InactiveUserError
            Если учётная запись деактивирована.
        ActiveVerificationTokenExistsError
            Если конкурентный выпуск дважды привёл к нарушению
            уникальности пригодного токена.
        """
        claims = self._token_verifier.verify(command.access_token)

        if await self._token_blacklist.is_revoked(claims.token_id):
            raise TokenRevokedError("Passed access token has been revoked.")

        async with self._uow:
            identity = await self._uow.identities.get_by_id(claims.user_id)

            if identity is None:
                raise IdentityNotFoundError(f"Identity {claims.user_id} not found.")

            email = identity.email

        rate_limit = await self._rate_limiter.acquire(
            "email_verification",
            RateLimitCheck(
                scope="email",
                subject=email.value,
                limit=self._rate_limit,
                window_seconds=self._rate_window_seconds,
            ),
            RateLimitCheck(
                scope="origin",
                subject=command.origin,
                limit=self._rate_limit,
                window_seconds=self._rate_window_seconds,
            ),
        )

        if not rate_limit.allowed:
            raise RateLimitExceededError(
                retry_after=rate_limit.retry_after,
                limit=rate_limit.limit,
                remaining=rate_limit.remaining,
            )

        open_token = await self._issue_verification_token(claims.user_id)

        if open_token is not None:
            await self._delivery.deliver(email=email, token=open_token)

        return IssueEmailVerificationResult(
            limit=rate_limit.limit, remaining=rate_limit.remaining
        )

    async def _issue_verification_token(self, identity_id: UUID) -> str | None:
        """Атомарно заменить активный токен подтверждения.

        В одной транзакции аннулирует прежние пригодные токены учётной
        записи с назначением ``EMAIL_VERIFICATION`` и сохраняет новый
        токен с хешем открытого значения и сроком действия из настроек.
        При конкурентном нарушении частичного уникального индекса
        транзакция повторяется один раз.

        Parameters
        ----------
        identity_id : UUID
            Идентификатор учётной записи владельца токена.

        Returns
        -------
        str | None
            Открытое значение выпущенного токена либо ``None``, если
            адрес электронной почты уже подтверждён и новый токен
            не требуется.

        Raises
        ------
        IdentityNotFoundError
            Если учётная запись отсутствует.
        InactiveUserError
            Если учётная запись деактивирована.
        ActiveVerificationTokenExistsError
            Если конкурентный выпуск дважды привёл к нарушению
            уникальности пригодного токена.
        """
        for attempt in range(2):
            try:
                async with self._uow:
                    identity = await self._uow.identities.get_by_id(identity_id)

                    if identity is None:
                        raise IdentityNotFoundError(
                            f"Identity {identity_id} not found."
                        )

                    if not identity.is_active:
                        raise InactiveUserError(identity.id)

                    if identity.email_verified:
                        return None

                    now = datetime.now(UTC)
                    open_token = self._token_generator.generate()
                    token = VerificationToken.issue(
                        id=uuid4(),
                        identity_id=identity.id,
                        token_hash=self._token_hasher.hash(open_token),
                        purpose=VerificationTokenPurpose.EMAIL_VERIFICATION,
                        expires_at=now
                        + timedelta(hours=self._verification_token_lifetime_hours),
                        now=now,
                    )

                    await (
                        self._uow.verification_tokens.invalidate_active_by_identity_id(
                            identity.id,
                            VerificationTokenPurpose.EMAIL_VERIFICATION,
                            at=now,
                        )
                    )
                    await self._uow.verification_tokens.add(token)

                return open_token
            except ActiveVerificationTokenExistsError:
                if attempt == 1:
                    raise

        raise AssertionError("Unreachable retry state.")
