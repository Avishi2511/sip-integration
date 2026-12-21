from __future__ import annotations

import pytest
from cryptography.fernet import Fernet

from sip_connect.config import Settings
from sip_connect.db import SessionFactory, make_session_factory
from sip_connect.secret_store import SecretStore
from sip_connect.security import SecretBox

VOBIZ_IPS = ("203.0.113.10", "203.0.113.11")

pytest_plugins = ["tests.world"]


@pytest.fixture
def settings(tmp_path) -> Settings:  # type: ignore[no-untyped-def]
    return Settings(
        secret_key=Fernet.generate_key().decode(),
        database_url=f"sqlite:///{tmp_path / 'test.db'}",
        vobiz_api_base="https://vobiz.test/api/v1",
        vobiz_console_base="https://console.vobiz.test",
        vobiz_signaling_ips=VOBIZ_IPS,
        vapi_api_base="https://vapi.test",
        vapi_eu_api_base="https://eu.vapi.test",
        retell_api_base="https://retell.test",
        elevenlabs_api_base="https://elevenlabs.test",
        elevenlabs_residency_api_base="https://{region}.elevenlabs.test",
        http_timeout=2.0,
    )


@pytest.fixture
def sessions(settings: Settings) -> SessionFactory:
    return make_session_factory(settings.database_url)


@pytest.fixture
def secret_store(settings: Settings, sessions: SessionFactory) -> SecretStore:
    return SecretStore(sessions, SecretBox(settings.secret_key))
