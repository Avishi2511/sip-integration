"""The partner adapter interface: maps the generic steps onto one partner's API."""

from __future__ import annotations

from abc import ABC, abstractmethod
from dataclasses import dataclass, field
from typing import Any, Literal

from sip_connect.steps import Direction


class StepError(Exception):
    """A step failed for a reason we can explain in plain words, with a fix."""

    def __init__(
        self,
        code: str,
        message: str,
        hint: str | None = None,
        details: list[dict[str, Any]] | None = None,
        extra: dict[str, Any] | None = None,
    ) -> None:
        super().__init__(message)
        self.code = code
        self.message = message
        self.hint = hint
        self.details = details
        # Structured values the UI acts on, e.g. the route to confirm moving a number off.
        self.extra = extra or {}


@dataclass(frozen=True)
class Agent:
    id: str
    name: str


@dataclass(frozen=True)
class CreatedObject:
    side: Literal["vobiz", "partner"]
    type: str
    id: str
    label: str
    console_link: str | None = None
    reused: bool = False

    def as_dict(self) -> dict[str, Any]:
        return {
            "side": self.side,
            "type": self.type,
            "id": self.id,
            "label": self.label,
            "console_link": self.console_link,
            "reused": self.reused,
        }


@dataclass(frozen=True)
class StepOutcome:
    status: Literal["done", "skipped"] = "done"
    object: CreatedObject | None = None
    note: str | None = None


@dataclass(frozen=True)
class Mismatch:
    """A value that differs between what we wrote and what a side holds."""

    side: Literal["vobiz", "partner"]
    field: str
    expected: str
    actual: str
    fix_step: str


@dataclass
class PartnerContext:
    """What a partner step needs. `state` is the run context, saved after every step."""

    name: str
    number_e164: str
    agent_id: str
    direction: Direction
    region: str | None
    signaling_ips: tuple[str, ...]
    state: dict[str, Any] = field(default_factory=dict)
    sip_password: str | None = None

    @property
    def inbound(self) -> bool:
        return self.direction in (Direction.BOTH, Direction.INBOUND)

    @property
    def outbound(self) -> bool:
        return self.direction in (Direction.BOTH, Direction.OUTBOUND)

    @property
    def trunk_domain(self) -> str | None:
        value = self.state.get("trunk_domain")
        return str(value) if value else None

    @property
    def sip_username(self) -> str | None:
        value = self.state.get("sip_username")
        return str(value) if value else None

    def require_trunk_login(self) -> tuple[str, str, str]:
        """Trunk domain, username and password, which must reach the partner unchanged."""
        if not self.trunk_domain or not self.sip_username:
            raise StepError(
                "missing_outbound_trunk",
                "The Vobiz outbound trunk isn't set up yet.",
                "Retry steps 1.1 and 1.2 first.",
            )
        if not self.sip_password:
            raise StepError(
                "sip_password_expired",
                "The SIP password is no longer held; Vobiz never returns it again.",
                "Retry step 1.1 to rotate the login, then this step.",
            )
        return self.trunk_domain, self.sip_username, self.sip_password

    def require_signaling_ips(self) -> tuple[str, ...]:
        if not self.signaling_ips:
            raise StepError(
                "no_signaling_ips",
                "The Vobiz signaling IP list isn't configured on this server.",
                "Set VOBIZ_SIGNALING_IPS from the Vobiz IP whitelisting page.",
            )
        return self.signaling_ips


@dataclass(frozen=True)
class KeyField:
    name: str
    label: str
    secret: bool
    help_url: str | None = None
    choices: tuple[str, ...] = ()


class PartnerAdapter(ABC):
    key: str
    display_name: str
    # Retell won't import a number without the outbound trunk's address, even for inbound only.
    needs_outbound_trunk_for_inbound: bool = False
    key_fields: tuple[KeyField, ...] = ()
    regions: tuple[str, ...] = ()
    # Transport Vobiz must use to forward calls to the partner (step 3.1).
    inbound_transport: str = "udp"

    @abstractmethod
    async def aclose(self) -> None: ...

    @abstractmethod
    async def list_agents(self) -> list[Agent]:
        """Step 0.2: confirms the key works and lists the agents to pick from."""

    @abstractmethod
    async def register_trunk(self, ctx: PartnerContext) -> StepOutcome:
        """Step 2.1."""

    @abstractmethod
    async def allow_vobiz(self, ctx: PartnerContext) -> StepOutcome:
        """Step 2.2."""

    @abstractmethod
    async def import_number(self, ctx: PartnerContext) -> StepOutcome:
        """Step 2.3."""

    @abstractmethod
    async def attach_agent(self, ctx: PartnerContext) -> StepOutcome:
        """Step 2.4."""

    @abstractmethod
    async def inbound_address(self, ctx: PartnerContext) -> str:
        """Step 2.5: the bare host[:port] Vobiz should forward calls to."""

    @abstractmethod
    async def cross_check(self, ctx: PartnerContext) -> list[Mismatch]:
        """Step 4.1, partner side."""

    @abstractmethod
    async def remove_number(self, ctx: PartnerContext) -> None:
        """Undo 2.3/2.4. Must succeed if the number is already gone."""

    @abstractmethod
    async def remove_trunk(self, ctx: PartnerContext) -> None:
        """Undo 2.1/2.2. Must succeed if the trunk is already gone."""

    @abstractmethod
    async def place_test_call(self, ctx: PartnerContext, to_number: str) -> dict[str, Any]:
        """Step 4.2 outbound: the agent calls `to_number` from the connected number."""
