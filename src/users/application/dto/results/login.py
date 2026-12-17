from dataclasses import dataclass


@dataclass(frozen=True, slots=True)
class LoginResult:
    """Результат успешной аутентификации пользователя.

    Содержит access и refresh токены, возвращаемые пользователю
    для дальнейшей авторизации, а также значения, полученные в результате
    ограничения частоты выполнения операции.

    Attributes
    ----------
    access_token : str
        Access JWT для аутентификации запросов.
    refresh_token : str
        Refresh JWT для обновления сессии.
    limit : int
        Максимальное количество запросов, разрешённое в текущем
        окне ограничения.
    remaining : int
        Количество запросов, доступных после учёта текущего.
        Значение ``0`` означает, что лимит исчерпан.
    """

    access_token: str
    refresh_token: str
    limit: int
    remaining: int
