"""Request bodies. Keys only ever arrive in bodies (never URLs) and are hidden from reprs."""

from __future__ import annotations

from typing import Literal

from pydantic import BaseModel, Field

from sip_connect.steps import Direction


class KeysIn(BaseModel):
    """Keys the user re-enters when they weren't saved (retry after expiry, undo, disconnect)."""

    vobiz_auth_token: str | None = Field(default=None, repr=False)
    partner_keys: dict[str, str] | None = Field(default=None, repr=False)


class ValidateRequest(BaseModel):
    partner: str
    vobiz_auth_id: str = ""
    vobiz_auth_token: str = Field(default="", repr=False)
    partner_keys: dict[str, str] = Field(default_factory=dict, repr=False)
    number: str | None = None
    direction: Direction = Direction.BOTH


class ConnectRequest(BaseModel):
    partner: str
    vobiz_auth_id: str
    vobiz_auth_token: str = Field(repr=False)
    partner_keys: dict[str, str] = Field(repr=False)
    number: str
    agent_id: str
    agent_name: str = ""
    direction: Direction = Direction.BOTH
    region: str | None = None
    # Opt-in: keep keys (encrypted) for Disconnect, re-sync and rotation.
    save_keys: bool = False
    # The user's explicit yes to move the number off its current route, naming that route.
    confirm_move_route: str | None = None
    # Re-run an earlier connection: same names, so existing objects are found and reused.
    resume_connection_id: str | None = None


class RetryRequest(KeysIn):
    # Re-run from an earlier step, e.g. the step that wrote a value the cross-check flagged.
    from_step: str | None = None
    confirm_move_route: str | None = None
    # The user set the forwarding address's transport in the Vobiz Console (TCP/TLS partners).
    transport_confirmed: bool = False


class TestCallRequest(KeysIn):
    __test__ = False  # not a pytest test class

    direction: Literal["outbound", "inbound"]
    to_number: str | None = None
    confirm: bool = False
