import pytest

from sip_connect.config import ConfigError, Settings


def test_from_env_requires_secret_key(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("SIP_CONNECT_SECRET_KEY", raising=False)
    with pytest.raises(ConfigError, match="SIP_CONNECT_SECRET_KEY"):
        Settings.from_env()


def test_from_env_parses_ip_list_and_strips_slashes(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("SIP_CONNECT_SECRET_KEY", "k")
    monkeypatch.setenv("VOBIZ_SIGNALING_IPS", " 10.0.0.1, 10.0.0.2 ,,")
    monkeypatch.setenv("VOBIZ_API_BASE", "https://vobiz.example/api/")
    settings = Settings.from_env()
    assert settings.vobiz_signaling_ips == ("10.0.0.1", "10.0.0.2")
    assert settings.vobiz_api_base == "https://vobiz.example/api"


def test_from_env_rejects_bad_number(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("SIP_CONNECT_SECRET_KEY", "k")
    monkeypatch.setenv("SIP_CONNECT_RATE_LIMIT", "lots")
    with pytest.raises(ConfigError, match="numeric"):
        Settings.from_env()
