"""Value formats that partners are strict about: E.164 numbers, bare SIP hosts, object names."""

from __future__ import annotations

import re
import secrets

_E164_DIGITS = re.compile(r"^\d{8,15}$")
_HOST = re.compile(r"^[A-Za-z0-9._-]+(:\d{1,5})?$")


class FormatError(ValueError):
    """A value can't be put into the format a partner expects."""


def to_e164(raw: str) -> str:
    """Return the number as E.164 (`+` and 8 to 15 digits), dropping spaces, dashes and dots."""
    digits = re.sub(r"[\s().-]", "", raw.strip())
    if digits.startswith("00"):
        digits = digits[2:]
    digits = digits.removeprefix("+")
    if not _E164_DIGITS.match(digits):
        raise FormatError(f"{raw!r} is not a phone number in international format.")
    return f"+{digits}"


def bare_host(value: str) -> str:
    """Return `host[:port]` with no `sip:` scheme, which partners reject in address fields."""
    host = value.strip()
    for scheme in ("sips:", "sip:"):
        if host.lower().startswith(scheme):
            host = host[len(scheme) :]
    host = host.split(";", 1)[0].rstrip("/")
    if not _HOST.match(host):
        raise FormatError(f"{value!r} is not a SIP host.")
    return host


def sip_uri(host: str) -> str:
    """The Vobiz origination URI API wants the `sip:` scheme, unlike the Console."""
    return f"sip:{bare_host(host)}"


def new_connection_id() -> str:
    return secrets.token_hex(5)


def new_run_id() -> str:
    return f"run_{secrets.token_hex(4)}"


def object_name(partner: str, connection_id: str) -> str:
    """Every object the flow creates carries this name, so re-runs and Disconnect can find it."""
    return f"vobiz-connect-{partner}-{connection_id}"
