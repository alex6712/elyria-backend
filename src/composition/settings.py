from functools import lru_cache
from typing import Any, Literal, cast

from pydantic import (
    AnyHttpUrl,
    PositiveInt,
    PostgresDsn,
    RedisDsn,
    TypeAdapter,
    ValidationError,
    field_validator,
)
from pydantic_settings import BaseSettings, SettingsConfigDict

from src.composition.paths import BASE_DIR

_CORS_LIST_ADAPTER = TypeAdapter(list[str])
"""Валидатор для приведения сырых данных к ``list[str]``.

Используется в :func:`Settings._assemble_cors_origins` для валидации
JSON-массива (``validate_json``) или уже готового списка (``validate_python``)
источников CORS. Вынесен на уровень модуля, чтобы не создавать адаптер
заново при каждом вызове валидатора.

При несоответствии данных типу ``list[str]`` выбрасывает
``pydantic.ValidationError``.
"""


class Settings(BaseSettings):
    """Конфигурация приложения.

    Загружает и валидирует настройки из ``.env``-файла в корне проекта.
    Разделена на логические группы:

    * **API** - CORS, текущий путь версии API;
    * **Database** - параметры подключения к PostgreSQL;
    * **Cache** - параметры подключения к Redis;
    * **Storage** - параметры подключения к MinIO (S3-совместимое хранилище);
    * **Auth** - JWT-токены, куки, ключи подписи, токены подтверждения email
      и ограничение частоты запросов подтверждения email и входа.

    Поля с грифом безопасности (пароли, ключи) должны быть исключены
    из VCS и задаваться исключительно через переменные окружения
    или ``.env``-файл.

    See Also
    --------
    get_settings : Фабрика с кешированием для получения единственного
                   экземпляра настроек.
    """

    BACKEND_CORS_ORIGINS: list[str]
    """Список источников для CORS Middleware.

    Принимает JSON-массив (``'["https://a.com"]'``) или строку
    с разделителями-запятыми (``'https://a.com, https://b.com'``).
    """

    @field_validator("BACKEND_CORS_ORIGINS", mode="before")
    @classmethod
    def _assemble_cors_origins(cls, value: Any) -> list[str]:
        """Нормализует список CORS-источников.

        Допускает два формата ввода:

        * **JSON-массив** - ``'["https://a.com","https://b.com"]'``;
        * **Строка с разделителями-запятыми** - ``'https://a.com, https://b.com'``.

        Поскольку ``enable_decoding=False`` отключает встроенный JSON-декодинг
        pydantic-settings, парсинг и валидация JSON-массива делегируются
        отдельному ``TypeAdapter(list[str])``, что даёт строго типизированный
        результат без ``Any`` в теле функции.

        Parameters
        ----------
        value : Any
            Сырое значение из переменной окружения.

        Returns
        -------
        list[str]
            Нормализованный список разрешённых источников.

        Raises
        ------
        ValueError
            Если значение - невалидный JSON, JSON/список содержит не-строки,
            либо тип значения не поддерживается.
        """
        if isinstance(value, str):
            stripped = value.strip()

            if stripped.startswith("["):
                try:
                    return _CORS_LIST_ADAPTER.validate_json(stripped)
                except ValidationError as e:
                    raise ValueError(f"Invalid BACKEND_CORS_ORIGINS JSON: {e}") from e

            return [i.strip() for i in stripped.split(",") if i.strip()]

        try:
            return _CORS_LIST_ADAPTER.validate_python(value)
        except ValidationError as e:
            raise ValueError(f"Invalid BACKEND_CORS_ORIGINS: {e}") from e

    CURRENT_API_PATH: str
    """Префикс URL для всех эндпоинтов текущей версии API."""

    POSTGRES_USER: str
    """Пользователь базы данных для подключения."""

    POSTGRES_PASSWORD: str
    """Пароль пользователя для подключения к базе данных."""

    POSTGRES_PORT: int
    """Порт базы данных."""

    POSTGRES_DB: str
    """Название базы данных."""

    POSTGRES_DSN: PostgresDsn
    """Строка подключения (ссылка) к базе данных."""

    REDIS_HOST: str
    """Хост Redis."""

    REDIS_PASSWORD: str
    """Пароль для подключения к Redis."""

    REDIS_PORT: int
    """Порт Redis."""

    REDIS_DB: int
    """Номер базы данных Redis."""

    REDIS_URL: RedisDsn
    """URL Redis."""

    MINIO_HOST: AnyHttpUrl
    """Наименование хоста, на котором размещён сервер MinIO."""

    MINIO_ROOT_USER: str
    """MinIO Access key (root пользователь)."""

    MINIO_ROOT_PASSWORD: str
    """MinIO Secret key (пароль root пользователя)."""

    MINIO_BUCKET_NAME: str
    """Наименование бакета на сервере MinIO."""

    PRESIGNED_URL_EXPIRATION: int
    """Базовое время жизни Presigned URL на загрузку файлов (в секундах)."""

    PRIVATE_SIGNATURE_KEY_PASSWORD: str
    """Пароль для дешифровки зашифрованного приватного ключа подписи JWT."""

    JWS_ALGORITHM: str
    """Алгоритм подписи JWT."""

    ACCESS_TOKEN_LIFETIME_MINUTES: int
    """Время жизни access-токена в минутах."""

    REFRESH_TOKEN_LIFETIME_DAYS: int
    """Время жизни refresh-токена в днях."""

    HMAC_SECRET_KEY: str
    """Секретный ключ хеширования токенов обновления."""

    VERIFICATION_TOKEN_LIFETIME_HOURS: PositiveInt
    """Время жизни токена подтверждения email в часах.

    Должно быть строго больше нуля. Нулевое или отрицательное
    значение отвергается на этапе загрузки конфигурации.
    """

    EMAIL_VERIFICATION_RATE_LIMIT: PositiveInt
    """Максимальное количество запросов подтверждения email
    в пределах одного окна ограничения частоты.

    Должно быть строго больше нуля: ноль запросов на операцию
    не является допустимым намерением, а ошибкой развёртывания.
    """

    EMAIL_VERIFICATION_RATE_WINDOW_SECONDS: PositiveInt
    """Продолжительность окна ограничения частоты запросов
    подтверждения email в секундах.

    Должно быть строго больше нуля.
    """

    LOGIN_ORIGIN_RATE_LIMIT: PositiveInt
    """Максимальное количество попыток входа с одного источника
    запроса в пределах одного окна ограничения частоты.

    Должно быть строго больше нуля.
    """

    LOGIN_ORIGIN_RATE_WINDOW_SECONDS: PositiveInt
    """Продолжительность окна ограничения частоты попыток входа
    с одного источника запроса в секундах.

    Должно быть строго больше нуля.
    """

    LOGIN_ACCOUNT_RATE_LIMIT: PositiveInt
    """Максимальное количество попыток входа в одну учётную запись
    в пределах одного окна ограничения частоты.

    Должно быть строго больше нуля.
    """

    LOGIN_ACCOUNT_RATE_WINDOW_SECONDS: PositiveInt
    """Продолжительность окна ограничения частоты попыток входа
    в одну учётную запись в секундах.

    Должно быть строго больше нуля.
    """

    LOGIN_PAIR_RATE_LIMIT: PositiveInt
    """Максимальное количество попыток входа с одного источника
    запроса в одну учётную запись в пределах одного окна
    ограничения частоты.

    Должно быть строго больше нуля.
    """

    LOGIN_PAIR_RATE_WINDOW_SECONDS: PositiveInt
    """Продолжительность окна ограничения частоты попыток входа
    с одного источника запроса в одну учётную запись в секундах.

    Должно быть строго больше нуля.
    """

    RATE_LIMIT_KEY_SECRET: str
    """Секретный ключ подписи идентификаторов счётчиков ограничения
    частоты запросов.

    Используется как ключ HMAC-SHA256 при вычислении идентификатора
    источника запроса, попадающего в имя счётчика. Отдельный от
    ``HMAC_SECRET_KEY``, поскольку секреты не должны использоваться
    для разных целей.

    Смена значения обесценивает все существующие счётчики: источники
    получают полное окно ограничения заново.
    """

    REFRESH_TOKEN_COOKIE_NAME: str
    """Имя cookie, в котором хранится JWT refresh-токен."""

    AUTH_COOKIE_PATH: str
    """Значение атрибута ``Path`` для auth-cookie."""

    AUTH_COOKIE_SECURE: bool
    """Значение атрибута ``Secure`` для auth-cookie.

    Должно быть ``True`` в production-окружении.
    """

    AUTH_COOKIE_SAMESITE: Literal["lax", "strict", "none"]
    """Значение атрибута ``SameSite`` для auth-cookie.

    Допустимые значения: ``"lax"``, ``"strict"``, ``"none"``.
    """

    AUTH_COOKIE_DOMAIN: str | None
    """Значение атрибута ``Domain`` для auth-cookie.

    При ``None`` cookie устанавливается только на текущий хост.
    Для шаринга между поддоменами используется значение
    вида ``".example.com"``.
    """

    @field_validator("AUTH_COOKIE_SAMESITE", mode="before")
    @classmethod
    def _validate_auth_cookie_samesite(
        cls, value: Any
    ) -> Literal["lax", "strict", "none"]:
        """Нормализует и валидирует значение ``SameSite`` для auth-cookie.

        Приводит значение к нижнему регистру и обрезает пробелы.
        Допустимы только три значения: ``"lax"``, ``"strict"``, ``"none"``.

        Parameters
        ----------
        value : Any
            Сырое значение из переменной окружения.

        Returns
        -------
        str
            Нормализованная строка ``SameSite``.

        Raises
        ------
        ValueError
            Если значение не является строкой или не входит в список
            допустимых значений.
        """
        if not isinstance(value, str):
            raise ValueError(
                f"AUTH_COOKIE_SAMESITE must be a string, got {type(value).__name__}."
            )

        normalized = value.strip().lower()

        if normalized not in {"lax", "strict", "none"}:
            raise ValueError(
                "AUTH_COOKIE_SAMESITE must be one of 'lax', 'strict', "
                + f"'none'; got {value!r}."
            )

        return cast(Literal["lax", "strict", "none"], normalized)

    @field_validator("AUTH_COOKIE_DOMAIN", mode="before")
    @classmethod
    def _normalize_auth_cookie_domain(cls, value: Any | None) -> str | None:
        """Нормализует значение ``Domain`` для auth-cookie.

        ``None`` (или отсутствие переменной) пропускается без изменений -
        в этом случае cookie устанавливается только на текущий хост.
        Строковые значения обрезаются по краям; пустая строка после обрезки
        приводится к ``None``.

        Parameters
        ----------
        value : Any | None
            Сырое значение из переменной окружения.

        Returns
        -------
        str | None
            Домен для cookie или ``None``.

        Raises
        ------
        ValueError
            Если значение не является строкой и не ``None``.
        """
        if value is None:
            return None

        if not isinstance(value, str):
            raise ValueError(
                "AUTH_COOKIE_DOMAIN must be a string or null, "
                + f"got {type(value).__name__}."
            )

        return value.strip() or None

    @field_validator("RATE_LIMIT_KEY_SECRET")
    @classmethod
    def _validate_rate_limit_key_secret(cls, value: str) -> str:
        """Проверить, что секрет ограничения частоты непустой.

        Пустой секрет не приводит к ошибке вычисления подписи, но
        делает её общедоступной: идентификатор источника запроса
        становится восстановимым перебором. Такой секрет отвергается
        при загрузке конфигурации.

        Parameters
        ----------
        value : str
            Секретный ключ подписи идентификаторов счётчиков.

        Returns
        -------
        str
            Секрет без обрамляющих пробелов.

        Raises
        ------
        ValueError
            Если значение пусто или состоит только из пробелов.
        """
        if not value.strip():
            raise ValueError("RATE_LIMIT_KEY_SECRET must be a non-empty string.")

        return value.strip()

    model_config = SettingsConfigDict(
        env_file=BASE_DIR / ".env",
        env_file_encoding="utf-8",
        case_sensitive=True,
        enable_decoding=False,
        extra="ignore",
    )


@lru_cache
def get_settings() -> Settings:
    """Получение объекта настроек приложения.

    Returns
    -------
    Settings
        Глобальный объект настроек приложения.
    """
    return Settings()  # type: ignore
