from datetime import timedelta

import pytest

from sip_connect.secret_store import SecretStore
from sip_connect.security import (
    REDACTED,
    SIP_PASSWORD_SPECIALS,
    SecretBox,
    SecretBoxError,
    generate_sip_password,
    redact,
)


def test_password_meets_vobiz_rules() -> None:
    for _ in range(50):
        password = generate_sip_password()
        assert 5 <= len(password) <= 20
        assert any(c in SIP_PASSWORD_SPECIALS for c in password)
        assert any(c.isdigit() for c in password)


def test_password_length_bounds() -> None:
    with pytest.raises(ValueError):
        generate_sip_password(21)


def test_redact_masks_nested_secrets() -> None:
    data = {
        "username": "u",
        "password": "p",
        "outboundAuthenticationPlan": {"authPassword": "p", "authUsername": "u"},
        "headers": [{"Authorization": "Bearer x"}],
        "sip_trunk_auth_password": "",
    }
    out = redact(data)
    assert out["username"] == "u"
    assert out["password"] == REDACTED
    assert out["outboundAuthenticationPlan"] == {"authPassword": REDACTED, "authUsername": "u"}
    assert out["headers"] == [{"Authorization": REDACTED}]
    assert out["sip_trunk_auth_password"] == ""


def test_secret_box_rejects_bad_key() -> None:
    with pytest.raises(SecretBoxError):
        SecretBox("not-a-key")


def test_secret_store_round_trip_and_expiry(secret_store: SecretStore) -> None:
    secret_store.put("c1:keys", {"api_key": "k"}, ttl=None)
    assert secret_store.get("c1:keys") == {"api_key": "k"}
    secret_store.put("c1:pw", {"password": "p"}, ttl=timedelta(seconds=-1))
    assert secret_store.get("c1:pw") is None
    secret_store.put("c1:pw2", {"password": "p"}, ttl=timedelta(seconds=-1))
    assert secret_store.purge_expired() == 1
    secret_store.delete("c1:keys")
    assert secret_store.get("c1:keys") is None
