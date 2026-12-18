import secrets


class SecretsVerificationTokenGenerator:
    """Генератор открытых токенов подтверждения на основе ``secrets``.

    Создаёт криптостойкое случайное значение, пригодное для передачи
    в URL, с энтропией 256 бит. Открытое значение не сохраняется
    в базе данных и не логируется.
    """

    _TOKEN_BYTES = 32

    def generate(self) -> str:
        """Сгенерировать открытое значение токена подтверждения.

        Returns
        -------
        str
            Криптостойкое случайное значение с энтропией 256 бит.
        """
        return secrets.token_urlsafe(self._TOKEN_BYTES)
