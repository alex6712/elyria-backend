"""Фейк порта ``RateLimiter`` для unit-тестов.

Позволяет программно задать решение ограничителя и зафиксировать
вызовы, не обращаясь к реальному хранилищу счётчиков.
"""

from collections.abc import Sequence

from src.shared.application.dto import RateLimitCheck, RateLimitDecision
from src.shared.application.exceptions import InvalidRateLimitParametersError


class FakeRateLimiter:
    """Фейк ограничителя частоты запросов.

    По умолчанию любой запрос разрешается. Установите
    ``is_allowed_result = False``, чтобы смоделировать
    исчерпание лимита.

    Attributes
    ----------
    calls : list[str]
        Обозначения источников запросов, по которым были выполнены
        вызовы, в порядке вызова. Для набора проверок источники
        добавляются в порядке проверок.
    is_allowed_result : bool
        Значение поля ``allowed`` в возвращаемых решениях.
    """

    def __init__(self, is_allowed_result: bool = True) -> None:
        self.calls: list[str] = []
        self.is_allowed_result = is_allowed_result

    async def acquire(
        self,
        operation: str,
        subject: str,
        *,
        limit: int,
        window_seconds: int,
        scope: str = "default",
    ) -> RateLimitDecision:
        """Зарегистрировать вызов и вернуть настроенное решение.

        Parameters
        ----------
        operation : str
            Обозначение ограничиваемой операции.
        subject : str
            Обозначение источника запроса.
        limit : int
            Лимит.
        window_seconds : int
            Продолжительность окна.
        scope : str, optional
            Обозначение размерности проверки. По умолчанию ``default``.

        Returns
        -------
        RateLimitDecision
            Решение с ``allowed``, равным ``is_allowed_result``,
            и ``retry_after``, равным 60 секундам при отказе.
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
        self,
        operation: str,  # noqa: ARG002
        checks: Sequence[RateLimitCheck],
    ) -> RateLimitDecision:
        """Зарегистрировать набор вызовов и вернуть настроенное решение.

        Parameters
        ----------
        operation : str
            Обозначение ограничиваемой операции (не используется
            фейком).
        checks : Sequence[RateLimitCheck]
            Проверки, по которым нужно вернуть решение.

        Returns
        -------
        RateLimitDecision
            Решение решающей проверки в соответствии с контрактом
            порта.

        Raises
        ------
        InvalidRateLimitParametersError
            Если набор проверок пуст.
        """
        if not checks:
            raise InvalidRateLimitParametersError(
                "At least one rate limit check is required."
            )

        self.calls.extend(check.subject for check in checks)

        decisions = tuple(
            RateLimitDecision(
                allowed=self.is_allowed_result,
                limit=check.limit,
                remaining=check.limit - 1 if self.is_allowed_result else 0,
                retry_after=0 if self.is_allowed_result else 60,
                reset_after=check.window_seconds,
            )
            for check in checks
        )

        denied = [decision for decision in decisions if not decision.allowed]

        if denied:
            return max(denied, key=lambda decision: decision.retry_after)

        return min(
            decisions,
            key=lambda decision: (decision.remaining, -decision.reset_after),
        )
