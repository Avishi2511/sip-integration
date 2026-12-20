"""The generic connect steps, their UI copy and the plan for a given direction.

Copy follows the PRD: status lines are present tense and end in "…" while running; Why? text is
at most two sentences and names the problem it prevents. {braces} are filled in at run time.
"""

from __future__ import annotations

from dataclasses import dataclass
from enum import StrEnum
from typing import Literal

Side = Literal["vobiz", "partner", "both"]


class Direction(StrEnum):
    BOTH = "both"
    INBOUND = "inbound"
    OUTBOUND = "outbound"


@dataclass(frozen=True)
class StepSpec:
    key: str
    phase: int
    side: Side
    title: str
    status_line: str
    why: str
    done_line: str


STEPS: dict[str, StepSpec] = {
    spec.key: spec
    for spec in (
        StepSpec(
            "1.1",
            1,
            "vobiz",
            "Create a SIP login",
            "Creating a SIP login for your agent on Vobiz…",
            "Vobiz only carries calls from a trunk that proves who it is, and this login is the "
            "proof. We generate a strong password and hand it straight to {partner}.",
            "SIP login created on Vobiz",
        ),
        StepSpec(
            "1.2",
            1,
            "vobiz",
            "Create the outbound trunk",
            "Creating your outbound trunk on Vobiz…",
            "The trunk is the door your agent's calls leave through. It gets its own address, "
            "<id>.sip.vobiz.ai; the generic sip.vobiz.ai fails silently.",
            "Outbound trunk created: {trunk_domain}",
        ),
        StepSpec(
            "2.1",
            2,
            "partner",
            "Register the Vobiz trunk",
            "Registering your Vobiz trunk on {partner}…",
            "{partner} sends your agent's calls to this address with this login. A wrong login "
            "gets 401; a wrong address fails silently.",
            "Vobiz trunk registered on {partner}",
        ),
        StepSpec(
            "2.2",
            2,
            "partner",
            "Let Vobiz in",
            "Allowing calls from Vobiz into {partner}…",
            "Some partners drop SIP from addresses they don't know. Vobiz can send from any of "
            "its signaling IPs, so we add all of them from the current list.",
            "Calls from Vobiz allowed into {partner}",
        ),
        StepSpec(
            "2.3",
            2,
            "partner",
            "Import the number",
            "Adding {number} to {partner}…",
            "{partner} routes calls by number. Importing it says the number is yours and which "
            "trunk carries it.",
            "{number} added to {partner}",
        ),
        StepSpec(
            "2.4",
            2,
            "partner",
            "Attach the agent",
            "Connecting {number} to {agent}…",
            "A number with no agent is answered, then dropped. Some partners set inbound and "
            "outbound agents separately, so we set both.",
            "{number} connected to {agent}",
        ),
        StepSpec(
            "2.5",
            2,
            "partner",
            "Get the inbound address",
            "Getting {partner}'s address for incoming calls…",
            "Vobiz needs to know where to forward calls to your number. Each partner has its own "
            "address, and Vapi only creates it in step 2.1.",
            "{partner} inbound address: {inbound_address}",
        ),
        StepSpec(
            "3.1",
            3,
            "vobiz",
            "Set the forwarding address",
            "Telling Vobiz where to forward incoming calls…",
            "This is where Vobiz sends calls to your number. We write it exactly as {partner} "
            "expects, with the right host and port.",
            "Forwarding address set: {origination_uri}",
        ),
        StepSpec(
            "3.2",
            3,
            "vobiz",
            "Create the inbound trunk",
            "Creating your inbound trunk on Vobiz…",
            "The inbound trunk holds the forwarding address. A trunk without a Primary URI has "
            "nowhere to send the call.",
            "Inbound trunk created on Vobiz",
        ),
        StepSpec(
            "3.3",
            3,
            "vobiz",
            "Link the number",
            "Linking {number} to your inbound trunk…",
            "This switch sends calls on your number to the trunk and on to your agent. It runs "
            "last, so no caller reaches a half-built path.",
            "{number} linked to your inbound trunk",
        ),
        StepSpec(
            "4.1",
            4,
            "both",
            "Cross-check both sides",
            "Checking that both sides match…",
            "Each value is compared with what the other side holds. This catches a mismatch "
            "before a caller does.",
            "Both sides match",
        ),
    )
}

PHASE_TITLES = {
    1: "Vobiz: the way out for your agent's calls",
    2: "{partner}: register Vobiz, the number and the agent",
    3: "Vobiz: the way in for callers",
    4: "Check",
}

TEST_CALL_STATUS = {
    "outbound": "Calling {to_number} from {agent}…",
    "inbound": "Waiting for your call to {number}…",
}
TEST_CALL_WHY = (
    "Only a real call proves audio flows both ways. It's billed at normal rates, so you start it "
    "and choose the number."
)


def build_plan(direction: Direction, *, needs_outbound_trunk_for_inbound: bool) -> list[str]:
    """Ordered step keys for a run.

    Outbound only skips 2.2 and phase 3. Inbound only skips phase 1 and 2.1, except for partners
    (Retell) that won't import a number without the outbound trunk's address.
    """
    keys = list(STEPS)
    if direction is Direction.OUTBOUND:
        return [k for k in keys if k != "2.2" and STEPS[k].phase != 3]
    if direction is Direction.INBOUND and not needs_outbound_trunk_for_inbound:
        return [k for k in keys if k != "2.1" and STEPS[k].phase != 1]
    return keys


class _Blank(dict[str, str]):
    def __missing__(self, key: str) -> str:
        return "{" + key + "}"


def fill(template: str, values: dict[str, str]) -> str:
    """Fill {placeholders}; unknown ones are left as they are rather than raising."""
    return template.format_map(_Blank(values))
