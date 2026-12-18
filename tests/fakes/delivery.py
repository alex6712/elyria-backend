"""Фейк порта доставки письма подтверждения email."""

from src.users.domain.value_objects import Email


class FakeEmailVerificationDelivery:
    """Фейк доставки письма подтверждения адреса электронной почты.

    Запоминает переданные адрес и открытый токен для проверок,
    не выполняя внешних вызовов.
    """

    def __init__(self) -> None:
        self.delivered: list[tuple[Email, str]] = []

    async def deliver(self, *, email: Email, token: str) -> None:
        self.delivered.append((email, token))
