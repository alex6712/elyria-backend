"""Фейк порта ``RateLimiter`` для unit-тестов.

Позволяет программно задать решение ограничителя и зафиксировать
вызовы, не обращаясь к реальному хранилищу счётчиков.
"""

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
    check_calls : list[tuple[RateLimitCheck, ...]]
        Наборы проверок, переданные в ``acquire``, в порядке вызова.
    is_allowed_result : bool
        Значение поля ``allowed`` в возвращаемых решениях.
    """

    def __init__(self, is_allowed_result: bool = True) -> None:
        self.calls: list[str] = []
        self.check_calls: list[tuple[RateLimitCheck, ...]] = []
        self.is_allowed_result = is_allowed_result

    async def acquire(
        self,
        operation: str,  # noqa: ARG002
        *checks: RateLimitCheck,
    ) -> RateLimitDecision:
        """Зарегистрировать набор вызовов и вернуть настроенное решение.

        Parameters
        ----------
        operation : str
            Обозначение ограничиваемой операции (не используется
            фейком).
        *checks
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
        self.check_calls.append(tuple(checks))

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
