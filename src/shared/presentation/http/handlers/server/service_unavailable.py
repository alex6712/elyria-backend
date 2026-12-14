from fastapi import FastAPI, Request, status
from fastapi.responses import JSONResponse

from src.shared.application.exceptions import StorageUnavailableError
from src.shared.presentation.http import APICode
from src.shared.presentation.http.schemas import StandardResponse


async def _storage_unavailable_error_handler(
    _request: Request, _exc: Exception
) -> JSONResponse:
    """Обработать недоступность внешнего хранилища.

    Возвращает клиенту ответ с HTTP 503 Service Unavailable, если
    операция не может быть выполнена из-за отсутствия соединения
    с хранилищем состояния или таймаута обращения к нему. Сообщение
    фиксировано и не раскрывает внутренние детали отказа.

    Parameters
    ----------
    _request : Request
        Объект запроса FastAPI, содержащий информацию о входящем
        HTTP-запросе (не используется).
    _exc : Exception
        Необработанное исключение (не используется при формировании
        ответа).

    Returns
    -------
    JSONResponse
        Ответ с ошибкой 503.
    """
    return JSONResponse(
        content=StandardResponse(
            code=APICode.SERVICE_UNAVAILABLE,
            detail="Service temporarily unavailable.",
        ).model_dump(mode="json"),
        status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
    )


def register(app: FastAPI) -> None:
    """Зарегистрировать обработчик недоступности хранилища на приложении.

    Parameters
    ----------
    app : FastAPI
        Экземпляр FastAPI-приложения, на который регистрируется
        обработчик.
    """
    app.add_exception_handler(
        StorageUnavailableError, _storage_unavailable_error_handler
    )
