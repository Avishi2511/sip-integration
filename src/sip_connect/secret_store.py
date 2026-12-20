"""Encrypted storage for partner keys and SIP passwords, with expiry.

Keys live only for the run (and its retry window) unless the user opts to save the connection.
The SIP password is kept for 24 hours so a stopped run can be retried, then discarded.
"""

from __future__ import annotations

import logging
from datetime import timedelta
from typing import Any

from sqlalchemy import delete, select

from sip_connect.db import SessionFactory, as_utc
from sip_connect.models import Secret, utcnow
from sip_connect.security import SecretBox

log = logging.getLogger(__name__)

RETRY_WINDOW = timedelta(hours=24)


def keys_secret_id(connection_id: str) -> str:
    return f"{connection_id}:keys"


def sip_password_secret_id(connection_id: str) -> str:
    return f"{connection_id}:sip_password"


class SecretStore:
    def __init__(self, sessions: SessionFactory, box: SecretBox) -> None:
        self._sessions = sessions
        self._box = box

    def put(self, secret_id: str, value: dict[str, Any], ttl: timedelta | None) -> None:
        expires_at = utcnow() + ttl if ttl is not None else None
        with self._sessions.begin() as session:
            row = session.get(Secret, secret_id)
            if row is None:
                session.add(
                    Secret(id=secret_id, ciphertext=self._box.seal(value), expires_at=expires_at)
                )
            else:
                row.ciphertext = self._box.seal(value)
                row.expires_at = expires_at

    def get(self, secret_id: str) -> dict[str, Any] | None:
        with self._sessions.begin() as session:
            row = session.get(Secret, secret_id)
            if row is None:
                return None
            if row.expires_at is not None and as_utc(row.expires_at) <= utcnow():
                session.delete(row)
                log.info("Discarded expired secret %s", secret_id)
                return None
            return self._box.open(row.ciphertext)

    def delete(self, secret_id: str) -> None:
        with self._sessions.begin() as session:
            session.execute(delete(Secret).where(Secret.id == secret_id))

    def purge_expired(self) -> int:
        now = utcnow()
        with self._sessions.begin() as session:
            rows = session.scalars(select(Secret).where(Secret.expires_at.is_not(None))).all()
            expired = [row for row in rows if row.expires_at and as_utc(row.expires_at) <= now]
            for row in expired:
                session.delete(row)
        return len(expired)
