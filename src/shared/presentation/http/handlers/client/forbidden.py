from fastapi import FastAPI, Request, status
from fastapi.responses import JSONResponse

from src.shared.application.exceptions import InsufficientAccessScopeError
from src.shared.presentation.http import APICode
from src.shared.presentation.http.schemas import StandardResponse


async def _insufficient_access_scope_error_handler(
    _request: Request, exc: Exception
) -> JSONResponse:
    """Обработать исключение InsufficientAccessScopeError.

    Возвращает клиенту ответ с HTTP 403 Forbidden, если предъявленный
    токен не предоставляет область доступа, необходимую для выполнения
    защищённой операции (например, используется ограниченный токен до
    подтверждения адреса электронной почты).

    Parameters
    ----------
    _request : Request
        Объект запроса FastAPI, содержащий информацию о входящем
        HTTP-запросе (не используется).
    exc : Exception
        Экземпляр исключения, из которого получается текст сообщения
        об ошибке.

    Returns
    -------
    JSONResponse
        Ответ с ошибкой 403.
    """
    return JSONResponse(
        content=StandardResponse(
            code=APICode.INSUFFICIENT_ACCESS_SCOPE, detail=str(exc)
        ).model_dump(mode="json"),
        status_code=status.HTTP_403_FORBIDDEN,
    )


def register(app: FastAPI) -> None:
    """Зарегистрировать обработчик недостаточной области доступа.

    Parameters
    ----------
    app : FastAPI
        Экземпляр FastAPI-приложения, на который регистрируется
        обработчик.
    """
    app.add_exception_handler(
        InsufficientAccessScopeError,
        _insufficient_access_scope_error_handler,
    )
