"""SIP password generation, log redaction and encryption of secrets at rest."""

from __future__ import annotations

import json
import secrets
import string
from typing import Any

from cryptography.fernet import Fernet, InvalidToken

# Vobiz password rules: 5 to 20 characters with at least one of these.
SIP_PASSWORD_SPECIALS = "~!@#$%^&*()_+"  # noqa: S105 - a character set, not a password
SIP_PASSWORD_LENGTH = 20

_SENSITIVE_PARTS = ("password", "token", "secret", "api_key", "apikey", "authorization", "key")
REDACTED = "***"


def generate_sip_password(length: int = SIP_PASSWORD_LENGTH) -> str:
    if not 5 <= length <= 20:
        raise ValueError("Vobiz SIP passwords must be 5 to 20 characters.")
    pools = (string.ascii_lowercase, string.ascii_uppercase, string.digits, SIP_PASSWORD_SPECIALS)
    chars = [secrets.choice(pool) for pool in pools]
    alphabet = "".join(pools)
    chars += [secrets.choice(alphabet) for _ in range(length - len(chars))]
    secrets.SystemRandom().shuffle(chars)
    return "".join(chars)


def _is_sensitive(key: str) -> bool:
    lowered = key.lower()
    return any(part in lowered for part in _SENSITIVE_PARTS)


def redact(value: Any) -> Any:
    """Return a copy with every value under a sensitive-looking key masked."""
    if isinstance(value, dict):
        return {
            k: (REDACTED if _is_sensitive(str(k)) and v not in (None, "") else redact(v))
            for k, v in value.items()
        }
    if isinstance(value, list):
        return [redact(item) for item in value]
    return value


class SecretBoxError(RuntimeError):
    """A secret could not be decrypted, usually because the server key changed."""


class SecretBox:
    """Encrypts JSON-serialisable secrets with the managed (Fernet) key."""

    def __init__(self, key: str) -> None:
        try:
            self._fernet = Fernet(key.encode())
        except ValueError as exc:
            raise SecretBoxError(
                "SIP_CONNECT_SECRET_KEY is not a valid Fernet key; see .env.example."
            ) from exc

    def seal(self, value: dict[str, Any]) -> bytes:
        return self._fernet.encrypt(json.dumps(value).encode())

    def open(self, token: bytes) -> dict[str, Any]:
        try:
            data: dict[str, Any] = json.loads(self._fernet.decrypt(token))
        except InvalidToken as exc:
            raise SecretBoxError("Stored secret could not be decrypted.") from exc
        return data
