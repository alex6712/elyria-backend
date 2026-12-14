import hashlib
import hmac
import re
from collections.abc import Sequence
from dataclasses import dataclass

from redis.asyncio import Redis as AsyncRedis
from redis.exceptions import ConnectionError as RedisConnectionError
from redis.exceptions import TimeoutError as RedisTimeoutError

from src.shared.application.dto import RateLimitCheck, RateLimitDecision
from src.shared.application.exceptions import (
    InvalidRateLimitParametersError,
    StorageUnavailableError,
)

_RATE_LIMIT_KEY_PREFIX = "rate-limit:"
"""Префикс Redis-ключа ограничителя частоты запросов."""

_RATE_LIMIT_KEY_SEPARATOR = ":"
"""Разделитель частей ключа счётчика."""

_KEY_SEGMENT_PATTERN = re.compile(r"^[a-z0-9]+(?:[-_][a-z0-9]+)*$")
"""Регулярное выражение, допускающее обозначение операции и размерности.

Название операции и обозначение размерности сохраняются в Redis
в открытом виде, поэтому допускаются только строчные буквы, цифры
и одиночные разделители ``-`` либо ``_``. Ограничение исключает
попадание в ключ произвольных пользовательских данных и сохраняет
однозначное разделение ключа по ``:``.
"""


@dataclass(frozen=True, slots=True)
class _PreparedRateLimitCheck(RateLimitCheck):
    """Проверка с вычисленным ключом счётчика.

    Наследует параметры ``RateLimitCheck`` и добавляет ключ,
    вычисленный адаптером. Наследование позволяет использовать
    подготовленную проверку там, где ожидается исходная.

    Attributes
    ----------
    redis_key : str
        Redis-ключ счётчика, соответствующий проверке.
    """

    redis_key: str


class RedisRateLimiter:
    """Реализация порта ``RateLimiter`` на основе Redis.

    Использует неподвижное окно: счётчик запросов хранится
    в Redis под ключом, производным от операции, размерности
    и источника запроса. Продолжительность окна задаётся временем
    жизни (TTL) счётчика, поэтому отдельная метка окончания окна
    в хранилище не требуется.

    Окно устанавливается одной командой ``SET ... NX EX``, которая
    создаёт счётчик только если ключ отсутствует. Таким образом
    окно не продлевается активностью внутри него, а его создание
    атомарно. Последующие обращения по тому же ключу только
    увеличивают значение счётчика.

    Набор проверок учитывается одной транзакцией ``MULTI/EXEC``:
    для каждого ключа выполняются ``SET ... NX EX``, ``INCR``
    и ``TTL``. Транзакция не откатывает команды, поэтому при отказе
    хотя бы по одной проверке счётчики остальных всё равно
    увеличиваются.

    Parameters
    ----------
    client : AsyncRedis
        Асинхронный клиент Redis.
    key_secret : bytes
        Секретный ключ, которым подписывается обозначение источника
        запроса при вычислении идентификатора счётчика.

    Notes
    -----
    Реализация удовлетворяет протоколу ``RateLimiter``
    структурно (duck typing) без явного наследования.

    Идентификатор счётчика образуется как HMAC-SHA256 от обозначения
    источника запроса: обычный хеш здесь непригоден, поскольку
    множество допустимых значений источника невелико (адреса
    электронной почты, адреса узлов) и открытый хеш поддаётся
    исчерпывающему перебору. Ключевая подпись делает перебор
    невозможным без знания секрета.

    Смена ``key_secret`` обесценивает все существующие счётчики:
    источники получают полное окно заново. Вращение секрета
    допустимо и не требует пересоздания самих счётчиков.

    Транспортные ошибки Redis (отсутствие соединения и таймауты)
    транслируются в ``StorageUnavailableError``. Прочие ошибки
    драйвера свидетельствуют о дефекте кода или конфигурации
    и пробрасываются без преобразования.
    """

    def __init__(self, client: AsyncRedis, *, key_secret: bytes) -> None:
        self._client = client
        self._key_secret = key_secret

    def _build_rate_limit_key(self, operation: str, scope: str, subject: str) -> str:
        """Сформировать Redis-ключ счётчика запросов.

        Название операции и обозначение размерности включаются
        в ключ в открытом виде, чтобы по перечню ключей Redis было
        видно, какая операция и какая размерность ограничивается.
        Обозначение источника запроса включается только в виде
        HMAC-SHA256, что не позволяет восстановить исходное значение
        по идентификатору счётчика.

        Parameters
        ----------
        operation : str
            Обозначение ограничиваемой операции.
        scope : str
            Обозначение размерности проверки.
        subject : str
            Обозначение источника запроса.

        Returns
        -------
        str
            Redis-ключ вида
            ``rate-limit:{операция}:{размерность}:{подпись}``.

        Raises
        ------
        InvalidRateLimitParametersError
            Если ``operation`` или ``scope`` не соответствуют
            допустимому формату, а также если любое из значений
            ``operation``, ``scope`` или ``subject`` пусто.
        """
        normalized_operation = operation.strip()

        if not _KEY_SEGMENT_PATTERN.fullmatch(normalized_operation):
            raise InvalidRateLimitParametersError(
                "Rate limit operation must match "
                + f"{_KEY_SEGMENT_PATTERN.pattern}, got {operation!r}."
            )

        normalized_scope = scope.strip()

        if not _KEY_SEGMENT_PATTERN.fullmatch(normalized_scope):
            raise InvalidRateLimitParametersError(
                "Rate limit scope must match "
                + f"{_KEY_SEGMENT_PATTERN.pattern}, got {scope!r}."
            )

        normalized_subject = subject.strip()

        if not normalized_subject:
            raise InvalidRateLimitParametersError(
                "Rate limit subject must be a non-empty string."
            )

        digest = hmac.new(
            self._key_secret, normalized_subject.encode("utf-8"), hashlib.sha256
        ).hexdigest()

        return _RATE_LIMIT_KEY_PREFIX + _RATE_LIMIT_KEY_SEPARATOR.join(
            (normalized_operation, normalized_scope, digest)
        )

    def _prepare_checks(
        self, operation: str, checks: Sequence[RateLimitCheck]
    ) -> list[_PreparedRateLimitCheck]:
        """Проверить набор проверок и построить ключи счётчиков.

        Parameters
        ----------
        operation : str
            Обозначение ограничиваемой операции, общее для набора.
        checks : Sequence[RateLimitCheck]
            Проверки, которые требуется учесть.

        Returns
        -------
        list[_PreparedRateLimitCheck]
            Проверки с вычисленными ключами счётчиков в порядке
            входного набора.

        Raises
        ------
        InvalidRateLimitParametersError
            Если набор пуст, параметры любой проверки некорректны,
            ``operation`` или ``scope`` не соответствуют допустимому
            формату, ``subject`` пуст либо две проверки образуют
            одинаковый ключ счётчика.
        """
        if not checks:
            raise InvalidRateLimitParametersError(
                "At least one rate limit check is required."
            )

        seen_keys: set[str] = set()
        prepared: list[_PreparedRateLimitCheck] = []

        for check in checks:
            if check.limit <= 0 or check.window_seconds <= 0:
                raise InvalidRateLimitParametersError(
                    "Rate limit parameters must be positive integers: "
                    + f"limit={check.limit}, "
                    + f"window_seconds={check.window_seconds}"
                )

            redis_key = self._build_rate_limit_key(
                operation, check.scope, check.subject
            )

            if redis_key in seen_keys:
                raise InvalidRateLimitParametersError(
                    "Rate limit checks must not produce duplicate keys: "
                    + f"operation={operation!r}, scope={check.scope!r}."
                )

            seen_keys.add(redis_key)
            prepared.append(
                _PreparedRateLimitCheck(
                    scope=check.scope,
                    subject=check.subject,
                    limit=check.limit,
                    window_seconds=check.window_seconds,
                    redis_key=redis_key,
                )
            )

        return prepared

    @staticmethod
    def _build_decision(
        check: RateLimitCheck, *, count: int, ttl: int | None
    ) -> RateLimitDecision:
        """Сформировать решение по одной проверке.

        Parameters
        ----------
        check : RateLimitCheck
            Проверка, по которой получены значения счётчика.
        count : int
            Значение счётчика после учёта текущего запроса.
        ttl : int | None
            Ответ команды ``TTL`` на ключ счётчика.

        Returns
        -------
        RateLimitDecision
            Решение по проверке с заполненными значениями счётчиков.
        """
        window_remaining = check.window_seconds if ttl is None or ttl < 0 else ttl
        allowed = count <= check.limit

        return RateLimitDecision(
            allowed=allowed,
            limit=check.limit,
            remaining=max(0, check.limit - count),
            retry_after=0 if allowed else max(1, window_remaining),
            reset_after=max(1, window_remaining),
        )

    @staticmethod
    def _get_controlling(decisions: Sequence[RateLimitDecision]) -> RateLimitDecision:
        """Выбрать решение, определяющее исход набора проверок.

        При отказе решающей считается отклонённая проверка с наибольшим
        ``retry_after``: именно она определяет, когда запрос снова
        станет доступным. При равенстве выбирается первая проверка
        во входном порядке.

        Если запрос разрешён всеми проверками, решающей считается
        проверка с наименьшим ``remaining``: она первой исчерпает
        лимит при продолжении запросов. При равенстве выбирается
        проверка с наибольшим ``reset_after``, затем первая во
        входном порядке.

        Parameters
        ----------
        decisions : Sequence[RateLimitDecision]
            Непустой набор решений в порядке проверок.

        Returns
        -------
        RateLimitDecision
            Решение решающей проверки.
        """
        if denied := [decision for decision in decisions if not decision.allowed]:
            return max(denied, key=lambda decision: decision.retry_after)

        return min(
            decisions,
            key=lambda decision: (decision.remaining, -decision.reset_after),
        )

    async def acquire(
        self,
        operation: str,
        subject: str,
        *,
        scope: str = "default",
        limit: int,
        window_seconds: int,
    ) -> RateLimitDecision:
        """Зарегистрировать запрос и получить решение по лимиту.

        Parameters
        ----------
        operation : str
            Обозначение ограничиваемой операции: сохраняется
            в ключе счётчика в открытом виде.
        subject : str
            Обозначение источника запроса: сохраняется в ключе
            счётчика только в виде HMAC-SHA256.
        scope : str, optional
            Обозначение размерности проверки: сохраняется в ключе
            счётчика в открытом виде. По умолчанию ``default``.
        limit : int
            Максимальное количество запросов, разрешённое в окне.
        window_seconds : int
            Продолжительность окна ограничения в секундах.

        Returns
        -------
        RateLimitDecision
            Вердикт по текущему запросу и значения счётчиков.
            Поле ``retry_after`` заполняется только при превышении
            лимита: для разрешённого запроса оно равно нулю.

        Raises
        ------
        InvalidRateLimitParametersError
            Если ``limit`` или ``window_seconds`` не являются
            положительными целыми числами, ``operation`` или
            ``scope`` не соответствуют допустимому формату либо
            любое из значений ``operation``, ``scope`` или ``subject``
            пусто.
        StorageUnavailableError
            Если хранилище счётчиков недоступно: не удалось
            установить соединение с Redis или истёк таймаут
            операции.
        """
        return await self.acquire_many(
            operation,
            (
                RateLimitCheck(
                    scope=scope,
                    subject=subject,
                    limit=limit,
                    window_seconds=window_seconds,
                ),
            ),
        )

    async def acquire_many(
        self, operation: str, checks: Sequence[RateLimitCheck]
    ) -> RateLimitDecision:
        """Зарегистрировать набор проверок и получить решение по лимитам.

        Все проверки учитываются одной транзакцией ``MULTI/EXEC``:
        для каждого ключа выполняются ``SET ... NX EX``, ``INCR``
        и ``TTL``. Транзакция не откатывает команды, поэтому при
        отказе хотя бы по одной проверке счётчики остальных всё равно
        увеличиваются.

        Parameters
        ----------
        operation : str
            Обозначение ограничиваемой операции, общее для всех
            проверок набора: сохраняется в ключах счётчиков
            в открытом виде.
        checks : Sequence[RateLimitCheck]
            Проверки, которые требуется учесть атомарно. Порядок
            проверок определяет выбор решающей проверки при равенстве
            значений.

        Returns
        -------
        RateLimitDecision
            Агрегированное решение: ``allowed`` истинно, если запрос
            разрешён всеми проверками; остальные поля взяты
            из решающей проверки.

        Raises
        ------
        InvalidRateLimitParametersError
            Если набор проверок пуст, параметры любой проверки
            некорректны, ``operation`` или ``scope`` не соответствуют
            допустимому формату, ``subject`` пуст либо две проверки
            образуют одинаковый ключ счётчика.
        StorageUnavailableError
            Если хранилище счётчиков недоступно: не удалось
            установить соединение с Redis или истёк таймаут
            операции.
        """
        prepared = self._prepare_checks(operation, checks)

        try:
            async with self._client.pipeline(transaction=True) as pipeline:
                for check in prepared:
                    _ = pipeline.set(
                        check.redis_key, 0, ex=check.window_seconds, nx=True
                    )
                    _ = pipeline.incr(check.redis_key)
                    _ = pipeline.ttl(check.redis_key)

                results = await pipeline.execute()
        except (RedisConnectionError, RedisTimeoutError) as e:
            raise StorageUnavailableError("Rate limit storage is unavailable.") from e

        decisions: list[RateLimitDecision] = []

        for index, check in enumerate(prepared):
            offset = index * 3
            _, count, ttl = results[offset : offset + 3]
            decisions.append(self._build_decision(check, count=int(count), ttl=ttl))

        return self._get_controlling(decisions)
