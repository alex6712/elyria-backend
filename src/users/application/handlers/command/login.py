from datetime import UTC, datetime, timedelta
from uuid import uuid4

from src.shared.application.dto import AccessScope, RateLimitCheck, TokenClaims
from src.shared.application.exceptions import RateLimitExceededError
from src.shared.application.ports.persistence import RateLimiter
from src.users.application.dto.commands import LoginCommand
from src.users.application.dto.results import LoginResult
from src.users.application.exceptions import IncorrectUsernameOrPasswordError
from src.users.application.ports import UsersUnitOfWork
from src.users.application.ports.security import (
    PasswordHasher,
    TokenHasher,
    TokenIssuer,
)
from src.users.domain.entities import Session
from src.users.domain.exceptions import InactiveUserError


class LoginCommandHandler:
    """Обработчик команды аутентификации пользователя.

    Выполняет проверку учётных данных пользователя (имя пользователя
    и пароль) и активности учётной записи. При успешной аутентификации
    создаёт новую сессию, выпуская access и refresh токены. Область
    доступа токенов вычисляется по признаку подтверждения адреса
    электронной почты: неподтверждённая учётная запись получает
    ограниченный доступ.

    Перед обращением к хранилищу учётных записей сценарий учитывает
    попытку входа ограничителем частоты по трём размерностям:
    источник запроса, учётная запись и их пара.

    Parameters
    ----------
    uow : UsersUnitOfWork
        Единица работы, обеспечивающая атомарный доступ к репозиториям
        учётных записей, профилей и сессий.
    rate_limiter : RateLimiter
        Ограничитель частоты попыток входа.
    password_hasher : PasswordHasher
        Сервис хеширования паролей для проверки учётных данных.
    token_issuer : TokenIssuer
        Сервис выпуска новых токенов.
    token_hasher : TokenHasher
        Сервис криптографического хеширования сырых токенов.
    origin_rate_limit : int
        Максимальное количество попыток входа с одного источника
        запроса в окне ограничения.
    origin_rate_window_seconds : int
        Продолжительность окна ограничения попыток входа с одного
        источника запроса в секундах.
    account_rate_limit : int
        Максимальное количество попыток входа в одну учётную запись
        в окне ограничения.
    account_rate_window_seconds : int
        Продолжительность окна ограничения попыток входа в одну
        учётную запись в секундах.
    pair_rate_limit : int
        Максимальное количество попыток входа с одного источника
        запроса в одну учётную запись в окне ограничения.
    pair_rate_window_seconds : int
        Продолжительность окна ограничения попыток входа с одного
        источника запроса в одну учётную запись в секундах.
    at_lifetime_minutes : int
        Время жизни выдаваемого access-токена в минутах.
    rt_lifetime_days : int
        Время жизни выдаваемого refresh-токена и связанной с ним сессии в днях.
    """

    def __init__(
        self,
        uow: UsersUnitOfWork,
        rate_limiter: RateLimiter,
        password_hasher: PasswordHasher,
        token_issuer: TokenIssuer,
        token_hasher: TokenHasher,
        origin_rate_limit: int,
        origin_rate_window_seconds: int,
        account_rate_limit: int,
        account_rate_window_seconds: int,
        pair_rate_limit: int,
        pair_rate_window_seconds: int,
        at_lifetime_minutes: int,
        rt_lifetime_days: int,
    ) -> None:
        self._uow = uow
        self._rate_limiter = rate_limiter
        self._password_hasher = password_hasher
        self._token_issuer = token_issuer
        self._token_hasher = token_hasher
        self._origin_rate_limit = origin_rate_limit
        self._origin_rate_window_seconds = origin_rate_window_seconds
        self._account_rate_limit = account_rate_limit
        self._account_rate_window_seconds = account_rate_window_seconds
        self._pair_rate_limit = pair_rate_limit
        self._pair_rate_window_seconds = pair_rate_window_seconds
        self._at_lifetime_minutes = at_lifetime_minutes
        self._rt_lifetime_days = rt_lifetime_days

    async def execute(self, command: LoginCommand) -> LoginResult:
        """Аутентифицировать пользователя и выпустить токены.

        Сначала учитывает попытку входа ограничителем частоты,
        затем выполняет поиск учётной записи по имени пользователя,
        проверяет соответствие пароля, создаёт новую сессию
        и выпускает access и refresh токены.

        Parameters
        ----------
        command : LoginCommand
            Данные для входа: имя пользователя, пароль и источник
            запроса.

        Returns
        -------
        LoginResult
            Результат аутентификации с access и refresh токенами
            и решением ограничителя частоты.

        Raises
        ------
        RateLimitExceededError
            Если хотя бы одна проверка ограничителя частоты
            не разрешила попытку входа.
        StorageUnavailableError
            Если хранилище счётчиков ограничителя недоступно.
        IncorrectUsernameOrPasswordError
            Если пользователь с указанным именем не найден
            или пароль не соответствует сохранённому хешу.
        InactiveUserError
            Если учётная запись пользователя деактивирована.
        """
        rate_limit = await self._rate_limiter.acquire(
            "login",
            RateLimitCheck(
                scope="origin",
                subject=command.origin,
                limit=self._origin_rate_limit,
                window_seconds=self._origin_rate_window_seconds,
            ),
            RateLimitCheck(
                scope="account",
                subject=command.username.value,
                limit=self._account_rate_limit,
                window_seconds=self._account_rate_window_seconds,
            ),
            RateLimitCheck(
                scope="pair",
                subject=f"{command.origin}\x00{command.username.value}",
                limit=self._pair_rate_limit,
                window_seconds=self._pair_rate_window_seconds,
            ),
        )

        if not rate_limit.allowed:
            raise RateLimitExceededError(
                retry_after=rate_limit.retry_after,
                limit=rate_limit.limit,
                remaining=rate_limit.remaining,
            )

        async with self._uow:
            identity = await self._uow.identities.get_by_username(command.username)

            if identity is None or not self._password_hasher.verify(
                command.password, identity.password_hash
            ):
                raise IncorrectUsernameOrPasswordError(
                    "Incorrect username or password."
                )

            if not identity.is_active:
                raise InactiveUserError(identity.id)

            scope = AccessScope.FULL if identity.email_verified else AccessScope.LIMITED

            now = datetime.now(UTC)
            refresh_expires_at = now + timedelta(days=self._rt_lifetime_days)

            refresh_token = self._token_issuer.issue(
                TokenClaims(
                    user_id=identity.id,
                    expires_at=refresh_expires_at,
                    issued_at=now,
                    token_id=uuid4(),
                    session_id=(session_id := uuid4()),
                    scope=scope,
                )
            )

            await self._uow.sessions.add(
                Session.issue(
                    id=session_id,
                    identity_id=identity.id,
                    session_secret=self._token_hasher.hash(refresh_token),
                    expires_at=refresh_expires_at,
                    now=now,
                )
            )

            access_token = self._token_issuer.issue(
                TokenClaims(
                    user_id=identity.id,
                    expires_at=now + timedelta(minutes=self._at_lifetime_minutes),
                    issued_at=now,
                    token_id=uuid4(),
                    session_id=session_id,
                    scope=scope,
                )
            )

        return LoginResult(
            access_token=access_token,
            refresh_token=refresh_token,
            limit=rate_limit.limit,
            remaining=rate_limit.remaining,
        )
