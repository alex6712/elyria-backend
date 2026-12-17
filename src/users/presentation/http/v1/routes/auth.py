import textwrap
from typing import Annotated

from fastapi import APIRouter, Body, Request, Response, status

from src.shared.presentation.http import APICode
from src.shared.presentation.http.dependencies import AccessTokenDependency
from src.shared.presentation.http.handlers.client.too_many_requests import (
    RETRY_AFTER_HEADER,
    X_RATE_LIMIT_LIMIT_HEADER,
    X_RATE_LIMIT_REMAINING_HEADER,
)
from src.shared.presentation.http.schemas import (
    StandardResponse,
    ValidationErrorResponse,
)
from src.users.application.dto.commands import (
    ChangePasswordCommand,
    LoginCommand,
    LogoutCommand,
    RefreshSessionCommand,
    RegisterUserCommand,
)
from src.users.domain.value_objects import DisplayName, Email, Password, Username
from src.users.presentation.http.dependencies import (
    AuthCookiesProviderDependency,
    ChangePasswordDependency,
    LoginUserDependency,
    LogoutDependency,
    RefreshSessionDependency,
    RegisterUserDependency,
)
from src.users.presentation.http.exceptions import (
    AccessTokenMissingError,
    RefreshTokenMissingError,
)
from src.users.presentation.http.v1.schemas import (
    ChangePasswordRequest,
    LoginRequest,
    LoginResponse,
    RefreshSessionResponse,
    RegisterUserRequest,
    RegisterUserResponse,
)

router = APIRouter(prefix="/auth", tags=["auth"])


@router.post(
    "/login",
    response_model=LoginResponse,
    status_code=status.HTTP_200_OK,
    summary="Вход в систему.",
    description=textwrap.dedent("""\
        Аутентифицирует пользователя по имени пользователя и паролю.

        Для входа требуется передать следующие данные:
        - ``username``: имя пользователя (логин);
        - ``password``: пароль пользователя.

        При успешной аутентификации система создаёт новую сессию,
        возвращает access-токен в теле ответа и устанавливает
        HttpOnly-cookie с refresh-токеном. В ответе также передаются
        заголовки ``X-Rate-Limit-Limit`` и ``X-Rate-Limit-Remaining``
        для решающей проверки ограничителя частоты.

        Попытка входа учитывается ограничителем частоты по источнику
        запроса, учётной записи и их паре. При исчерпании лимита
        возвращается ответ 429 с заголовками ``X-Rate-Limit-Limit``,
        ``X-Rate-Limit-Remaining`` и ``Retry-After``. Если хранилище
        счётчиков недоступно, возвращается ответ 503.

        В случае ошибки (неверные учётные данные, неактивная учётная
        запись или несоответствие данных требованиям) возвращается
        соответствующий HTTP-код и сообщение об ошибке.
    """),
    response_description="Успешная аутентификация",
    responses={
        status.HTTP_200_OK: {
            "model": LoginResponse,
            "description": "Успешная аутентификация.",
            "headers": {
                X_RATE_LIMIT_LIMIT_HEADER: {
                    "description": "Максимальное количество попыток входа в окне.",
                    "schema": {"type": "integer"},
                },
                X_RATE_LIMIT_REMAINING_HEADER: {
                    "description": "Количество попыток, доступных в текущем окне.",
                    "schema": {"type": "integer"},
                },
            },
        },
        status.HTTP_401_UNAUTHORIZED: {
            "model": StandardResponse,
            "description": "Неверное имя пользователя или пароль.",
            "content": {
                "application/json": {
                    "example": {
                        "code": APICode.INCORRECT_USERNAME_PASSWORD,
                        "detail": "Incorrect username or password.",
                    }
                }
            },
        },
        status.HTTP_403_FORBIDDEN: {
            "model": StandardResponse,
            "description": "Учётная запись пользователя деактивирована.",
            "content": {
                "application/json": {
                    "example": {
                        "code": APICode.INACTIVE_USER,
                        "detail": (
                            "User 3fa85f64-5717-4562-b3fc-2c963f66afa6 is inactive"
                        ),
                    }
                }
            },
        },
        status.HTTP_422_UNPROCESSABLE_CONTENT: {
            "model": ValidationErrorResponse,
            "description": "Данные запроса не соответствуют требованиям.",
            "content": {
                "application/json": {
                    "example": {
                        "code": APICode.VALIDATION_ERROR,
                        "detail": [
                            {
                                "type": "string_too_short",
                                "loc": ["body", "password"],
                                "msg": "String should have at least 15 characters",
                                "input": "short",
                            }
                        ],
                    }
                }
            },
        },
        status.HTTP_429_TOO_MANY_REQUESTS: {
            "model": StandardResponse,
            "description": "Превышен лимит попыток входа.",
            "headers": {
                X_RATE_LIMIT_LIMIT_HEADER: {
                    "description": "Максимальное количество попыток входа в окне.",
                    "schema": {"type": "integer"},
                },
                X_RATE_LIMIT_REMAINING_HEADER: {
                    "description": "Количество попыток, доступных в текущем окне.",
                    "schema": {"type": "integer"},
                },
                RETRY_AFTER_HEADER: {
                    "description": "Количество секунд до сброса окна ограничения.",
                    "schema": {"type": "integer"},
                },
            },
            "content": {
                "application/json": {
                    "example": {
                        "code": APICode.RATE_LIMIT_EXCEEDED,
                        "detail": (
                            "Rate limit exceeded: limit=5, remaining=0, retry_after=42s"
                        ),
                    }
                }
            },
        },
        status.HTTP_503_SERVICE_UNAVAILABLE: {
            "model": StandardResponse,
            "description": "Хранилище счётчиков ограничителя недоступно.",
            "content": {
                "application/json": {
                    "example": {
                        "code": APICode.SERVICE_UNAVAILABLE,
                        "detail": "Service temporarily unavailable.",
                    }
                }
            },
        },
    },
)
async def login(
    response: Response,
    request: Request,
    body: Annotated[LoginRequest, Body(description="Схема запроса на вход в систему.")],
    login_command_handler: LoginUserDependency,
    auth_cookies_provider: AuthCookiesProviderDependency,
) -> LoginResponse:
    """Вход пользователя в систему.

    Принимает учётные данные (имя пользователя и пароль), аутентифицирует
    пользователя и создаёт новую пользовательскую сессию.

    Parameters
    ----------
    response : Response
        Объект HTTP-ответа FastAPI. Используется для установки
        HttpOnly-cookie с refresh-токеном и заголовков ограничителя.
    request : Request
        Объект HTTP-запроса FastAPI. Источник запроса берётся
        из ``request.client.host``: адрес клиента уже восстановлен
        доверенными proxy-заголовками.
    body : LoginRequest
        Валидированная схема тела запроса, содержащая данные для входа:
        username (str) и password (str).
    login_command_handler : LoginCommandHandler
        Обработчик команды аутентификации пользователя, полученный через
        DI-зависимость FastAPI из контейнера приложения.
    auth_cookies_provider : AuthCookiesProvider
        Провайдер auth-cookie, полученный через DI-зависимость FastAPI
        из контейнера приложения. Используется для установки HttpOnly-cookie
        с refresh-токеном в ответ.

    Returns
    -------
    LoginResponse
        Ответ с кодом 200 и access-токеном для дальнейшей аутентификации
        запросов. Refresh-токен устанавливается отдельно в HttpOnly-cookie,
        заголовки ограничителя содержат параметры решающей проверки.
    """
    origin = request.client.host if request.client is not None else "unknown"

    result = await login_command_handler.execute(
        LoginCommand(
            username=Username(body.username),
            password=Password(body.password),
            origin=origin,
        )
    )

    auth_cookies_provider.set_refresh_token_cookie(
        response=response, refresh_token=result.refresh_token
    )

    response.headers[X_RATE_LIMIT_LIMIT_HEADER] = str(result.limit)
    response.headers[X_RATE_LIMIT_REMAINING_HEADER] = str(result.remaining)

    return LoginResponse(
        detail="User logged in successfully.", access_token=result.access_token
    )


@router.post(
    "/logout",
    status_code=status.HTTP_204_NO_CONTENT,
    summary="Завершение сессии пользователя.",
    description=textwrap.dedent("""\
        Завершает пользовательскую сессию и отзывает токены.

        Access-токен передаётся в заголовке ``Authorization``
        в формате ``Bearer <token>``. При успешном завершении сессии
        access-токен добавляется в чёрный список, связанная сессия
        помечается как отозванная, а HttpOnly-cookie с refresh-токеном
        удаляется из ответа.

        Операция идемпотентна: повторный вызов с отозванным токеном
        не является ошибкой.

        В случае ошибки (отсутствие access-токена, истёкший токен
        или недействительная подпись) возвращается соответствующий
        HTTP-код и сообщение об ошибке.
    """),
    response_description="Успешное завершение сессии (тело ответа отсутствует)",
)
async def logout(
    response: Response,
    access_token: AccessTokenDependency,
    logout_command_handler: LogoutDependency,
    auth_cookies_provider: AuthCookiesProviderDependency,
) -> None:
    """Завершение пользовательской сессии.

    Принимает access-токен из Bearer-заголовка, отзывает его
    и связанную с ним сессию, удаляет HttpOnly-cookie с refresh-токеном.

    Parameters
    ----------
    response : Response
        Объект HTTP-ответа FastAPI. Используется для удаления
        HttpOnly-cookie с refresh-токеном.
    access_token : str | None
        Строка access-токена из заголовка ``Authorization``
        входящего запроса (значение после слова ``Bearer``).
        Значение ``None`` означает отсутствие заголовка либо
        некорректную схему.
    logout_command_handler : LogoutCommandHandler
        Обработчик команды завершения сессии, полученный через
        DI-зависимость FastAPI из контейнера приложения.
    auth_cookies_provider : AuthCookiesProvider
        Провайдер auth-cookie, полученный через DI-зависимость FastAPI
        из контейнера приложения. Используется для удаления HttpOnly-cookie
        с refresh-токеном из ответа.

    Raises
    ------
    AccessTokenMissingError
        Если заголовок ``Authorization`` с Bearer-схемой отсутствует
        во входящем запросе либо имеет некорректный формат.
    """
    if access_token is None:
        raise AccessTokenMissingError(
            "Access token is missing. "
            + "Provide it in the Authorization: Bearer <token> header."
        )

    await logout_command_handler.execute(LogoutCommand(access_token=access_token))

    auth_cookies_provider.delete_refresh_token_cookie(response)


@router.post(
    "/refresh",
    response_model=RefreshSessionResponse,
    status_code=status.HTTP_200_OK,
    summary="Обновление пары токенов.",
    description=textwrap.dedent("""\
        Обновляет access и refresh токены по действующему refresh-токену.

        Refresh-токен передаётся не в теле запроса, а в HttpOnly-cookie,
        установленной при входе в систему или при предыдущем обновлении
        пары токенов.

        При успешном обновлении система ротирует сессию: предыдущий
        refresh-токен аннулируется, новый refresh-токен устанавливается
        в HttpOnly-cookie, а access-токен возвращается в теле ответа.

        В случае ошибки (отсутствие или недействительность refresh-токена,
        неактивная учётная запись, отсутствие или отзыв сессии) возвращается
        соответствующий HTTP-код и сообщение об ошибке.
    """),
    response_description="Успешное обновление пары токенов",
)
async def refresh(
    request: Request,
    response: Response,
    refresh_session_command_handler: RefreshSessionDependency,
    auth_cookies_provider: AuthCookiesProviderDependency,
) -> RefreshSessionResponse:
    """Обновление пары access/refresh токенов.

    Извлекает refresh-токен из HttpOnly-cookie входящего запроса,
    валидирует его и связанную с ним сессию, ротирует сессию
    и выпускает новую пару токенов.

    Parameters
    ----------
    request : Request
        Объект входящего HTTP-запроса FastAPI. Используется для чтения
        HttpOnly-cookie с refresh-токеном.
    response : Response
        Объект HTTP-ответа FastAPI. Используется для установки
        HttpOnly-cookie с новым refresh-токеном.
    refresh_session_command_handler : RefreshSessionCommandHandler
        Обработчик команды обновления пары токенов, полученный через
        DI-зависимость FastAPI из контейнера приложения.
    auth_cookies_provider : AuthCookiesProvider
        Провайдер auth-cookie, полученный через DI-зависимость FastAPI
        из контейнера приложения. Используется для чтения refresh-токена
        из cookie запроса и установки HttpOnly-cookie с новым refresh-токеном
        в ответ.

    Returns
    -------
    RefreshSessionResponse
        Ответ с кодом 200 и новым access-токеном для дальнейшей
        аутентификации запросов. Новый refresh-токен устанавливается
        отдельно в HttpOnly-cookie.

    Raises
    ------
    RefreshTokenMissingError
        Если cookie с refresh-токеном отсутствует во входящем запросе.
    """
    refresh_token = auth_cookies_provider.get_refresh_token_cookie(request)

    if refresh_token is None:
        raise RefreshTokenMissingError(
            "Refresh token is missing. Provide it in the refresh token cookie."
        )

    result = await refresh_session_command_handler.execute(
        RefreshSessionCommand(refresh_token=refresh_token)
    )

    auth_cookies_provider.set_refresh_token_cookie(
        response=response, refresh_token=result.refresh_token
    )

    return RefreshSessionResponse(
        detail="Session refreshed successfully.", access_token=result.access_token
    )


@router.post(
    "/register",
    response_model=RegisterUserResponse,
    status_code=status.HTTP_201_CREATED,
    summary="Регистрация пользователя.",
    description=textwrap.dedent("""\
        Создаёт новую учётную запись пользователя в системе.

        Для регистрации требуется передать следующие данные:
        - ``username``: уникальное имя пользователя;
        - ``email``: адрес электронной почты;
        - ``password``: пароль пользователя (должен соответствовать требованиям политики
        безопасности);
        - ``displayName``: отображаемое имя, которое будет видно другим пользователям.

        При успешной регистрации система создаёт учётную запись, инициализирует
        необходимые ресурсы и возвращает ответ со статусом ``201 Created``.
        В случае ошибки (например, при занятом ``username`` или ``email``
        либо несоответствии пароля требованиям) возвращается соответствующий
        HTTP-код и сообщение об ошибке.
    """),
    response_description="Успешная регистрация",
)
async def register(
    response: Response,
    body: Annotated[
        RegisterUserRequest,
        Body(description="Схема запроса на регистрацию пользователя."),
    ],
    register_user_command_handler: RegisterUserDependency,
    auth_cookies_provider: AuthCookiesProviderDependency,
) -> RegisterUserResponse:
    """Регистрация нового пользователя.

    Принимает данные для регистрации (имя пользователя, адрес электронной
    почты, пароль, отображаемое имя), создает нового пользователя в системе.

    Parameters
    ----------
    response : Response
        Объект HTTP-ответа FastAPI. Используется для установки
        HttpOnly-cookie с refresh-токеном.
    body : RegisterUserRequest
        Валидированная схема тела запроса, содержащая данные для регистрации:
        username (str), email (str), password (str) и display_name (str).
    register_user_command_handler : RegisterUserCommandHandler
        Обработчик команды регистрации пользователя, полученный через
        DI-зависимость FastAPI из контейнера приложения.
    auth_cookies_provider : AuthCookiesProvider
        Провайдер auth-cookie, полученный через DI-зависимость FastAPI
        из контейнера приложения. Используется для установки HttpOnly-cookie
        с refresh-токеном в ответ.

    Returns
    -------
    RegisterUserResponse
        Ответ с кодом 201, идентификатором созданного профиля,
        access-токеном для немедленной аутентификации и URI для получения
        профиля зарегистрировавшегося пользователя. Refresh-токен
        устанавливается отдельно в HttpOnly-cookie.
    """
    result = await register_user_command_handler.execute(
        RegisterUserCommand(
            username=Username(body.username),
            email=Email(body.email),
            password=Password(body.password),
            display_name=DisplayName(body.display_name),
        )
    )

    auth_cookies_provider.set_refresh_token_cookie(
        response=response, refresh_token=result.refresh_token
    )

    response.headers["Location"] = f"/v1/profiles/{result.profile_id}"

    return RegisterUserResponse(
        detail="User registered successfully.",
        profile_id=result.profile_id,
        access_token=result.access_token,
    )


@router.post(
    "/change-password",
    status_code=status.HTTP_204_NO_CONTENT,
    summary="Смена пароля пользователя.",
    response_description="Пароль успешно изменён (тело ответа отсутствует)",
    description=textwrap.dedent("""\
        Изменяет пароль аутентифицированного пользователя.

        Access-токен передаётся в заголовке ``Authorization``
        в формате ``Bearer <token>``. Для подтверждения операции
        в теле запроса передаются:

        - ``currentPassword``: текущий пароль пользователя;
        - ``newPassword``: новый пароль (должен отличаться от текущего
          и отсутствовать в известных утечках данных).

        При успешной смене пароля все прочие сессии пользователя
        отзываются; сессия, в контексте которой выполнена операция,
        остаётся активной, поэтому повторный вход на текущем устройстве
        не требуется.

        В случае ошибки (отсутствие или недействительность access-токена,
        отзыв токена, неверный текущий пароль, совпадение нового пароля
        со старым, пароль из утечки, неактивная учётная запись,
        конкурентное изменение) возвращается соответствующий HTTP-код
        и сообщение об ошибке.
    """),
)
async def change_password(
    body: Annotated[
        ChangePasswordRequest,
        Body(description="Схема запроса на смену пароля пользователя."),
    ],
    access_token: AccessTokenDependency,
    change_password_command_handler: ChangePasswordDependency,
) -> None:
    """Смена пароля текущего пользователя.

    Подтверждает операцию текущим паролем, заменяет его новым
    и отзывает все сессии пользователя, кроме текущей.

    Parameters
    ----------
    body : ChangePasswordRequest
        Валидированная схема тела запроса, содержащая текущий
        и новый пароли пользователя.
    access_token : str | None
        Строка access-токена из заголовка ``Authorization``
        входящего запроса (значение после слова ``Bearer``).
        Значение ``None`` означает отсутствие заголовка либо
        некорректную схему.
    change_password_command_handler : ChangePasswordCommandHandler
        Обработчик команды смены пароля, полученный через DI-зависимость
        FastAPI из контейнера приложения.

    Raises
    ------
    AccessTokenMissingError
        Если заголовок ``Authorization`` с Bearer-схемой отсутствует
        во входящем запросе либо имеет некорректный формат.
    """
    if access_token is None:
        raise AccessTokenMissingError(
            "Access token is missing. "
            + "Provide it in the Authorization: Bearer <token> header."
        )

    await change_password_command_handler.execute(
        ChangePasswordCommand(
            access_token=access_token,
            current_password=Password(body.current_password),
            new_password=Password(body.new_password),
        )
    )
