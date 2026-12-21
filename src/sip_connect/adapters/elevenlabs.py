"""ElevenLabs (Agents Platform) adapter.

Steps 2.1 and 2.2 are done by the import call: POST /v1/convai/phone-numbers with
provider sip_trunk and outbound_trunk_config (the Vobiz trunk domain without sip:, TCP, and the
login). Vobiz needs no allow-listing. Step 2.4 is PATCH /v1/convai/phone-numbers/{id} with
agent_id. Inbound goes to sip.rtc.elevenlabs.io:5060 over TCP, or the workspace's residency
host, such as sip.rtc.in.residency.elevenlabs.io:5060 for India.

The key needs Agents write and Voices read. Response field names for the trunk read-back are
read tolerantly (outbound_trunk / outbound_trunk_config).
"""

from __future__ import annotations

from typing import Any

import httpx

from sip_connect.adapters.base import (
    Agent,
    CreatedObject,
    KeyField,
    Mismatch,
    PartnerAdapter,
    PartnerContext,
    StepError,
    StepOutcome,
)
from sip_connect.adapters.http import ApiClient, ApiError, items, pick
from sip_connect.formats import FormatError, bare_host, to_e164

DASHBOARD = "https://elevenlabs.io/app/agents"
GLOBAL = "global"
TRANSPORT = "tcp"


def sip_host(region: str) -> str:
    if region == GLOBAL:
        return "sip.rtc.elevenlabs.io:5060"
    return f"sip.rtc.{region}.residency.elevenlabs.io:5060"


class ElevenLabsAdapter(PartnerAdapter):
    key = "elevenlabs"
    display_name = "ElevenLabs"
    inbound_transport = TRANSPORT
    regions = (GLOBAL, "eu", "in")
    key_fields = (
        KeyField(
            "api_key",
            "ElevenLabs API key (Agents write, Voices read)",
            True,
            "https://elevenlabs.io/app/settings/api-keys",
        ),
        KeyField("region", "Data residency", False, choices=regions),
    )

    def __init__(
        self,
        *,
        api_key: str,
        region: str | None,
        api_base: str,
        residency_api_base: str,
        timeout: float,
        transport: httpx.AsyncBaseTransport | None = None,
    ) -> None:
        self.region = (region or GLOBAL).lower()
        if self.region not in self.regions:
            raise StepError(
                "bad_region",
                f"ElevenLabs has no {region!r} data residency.",
                "Pick Global, EU or IN, matching your workspace.",
            )
        base = api_base if self.region == GLOBAL else residency_api_base.format(region=self.region)
        self._client = ApiClient(
            side="partner",
            base_url=base,
            headers={"xi-api-key": api_key},
            timeout=timeout,
            transport=transport,
        )

    async def aclose(self) -> None:
        await self._client.aclose()

    async def list_agents(self) -> list[Agent]:
        agents: list[Agent] = []
        cursor = None
        while True:
            params: dict[str, Any] = {"page_size": 100}
            if cursor:
                params["cursor"] = cursor
            body = await self._client.request("GET", "/v1/convai/agents", params=params)
            for obj in items(body, "agents"):
                if obj.get("agent_id"):
                    agents.append(
                        Agent(
                            id=obj["agent_id"], name=str(obj.get("name") or "") or obj["agent_id"]
                        )
                    )
            cursor = body.get("next_cursor") if isinstance(body, dict) else None
            if not (isinstance(body, dict) and body.get("has_more") and cursor):
                return agents

    async def register_trunk(self, ctx: PartnerContext) -> StepOutcome:
        return StepOutcome(status="skipped", note="ElevenLabs registers the trunk in step 2.3.")

    async def allow_vobiz(self, ctx: PartnerContext) -> StepOutcome:
        return StepOutcome(status="skipped", note="Not needed on ElevenLabs.")

    def _outbound_config(self, ctx: PartnerContext) -> dict[str, Any]:
        domain, username, password = ctx.require_trunk_login()
        return {
            "address": bare_host(domain),
            "transport": TRANSPORT,
            "media_encryption": "disabled",
            "credentials": {"username": username, "password": password},
        }

    async def _find_number(self, e164: str) -> dict[str, Any] | None:
        for obj in items(await self._client.request("GET", "/v1/convai/phone-numbers")):
            if _same_number(obj.get("phone_number"), e164):
                return obj
        return None

    async def import_number(self, ctx: PartnerContext) -> StepOutcome:
        existing = await self._find_number(ctx.number_e164)
        if existing is not None and existing.get("label") != ctx.name:
            raise StepError(
                "number_owned_elsewhere",
                f"{ctx.number_e164} is already on ElevenLabs, set up outside this flow.",
                "Remove it in ElevenLabs, or pick another number.",
            )
        if existing is not None:
            number_id, reused = str(pick(existing, "phone_number_id", "id")), True
            if ctx.outbound:
                # Carries a rotated password; the trunk settings can be patched in place.
                await self._client.request(
                    "PATCH",
                    f"/v1/convai/phone-numbers/{number_id}",
                    json={"outbound_trunk_config": self._outbound_config(ctx)},
                )
        else:
            body: dict[str, Any] = {
                "phone_number": ctx.number_e164,
                "label": ctx.name,
                "provider": "sip_trunk",
            }
            if ctx.outbound:
                body["outbound_trunk_config"] = self._outbound_config(ctx)
            try:
                created = await self._client.request("POST", "/v1/convai/phone-numbers", json=body)
            except ApiError as exc:
                if exc.status != 409:
                    raise
                # Not in this workspace (we looked first), yet ElevenLabs has it: another
                # workspace or account holds the number, e.g. a previous owner of a recycled DID.
                raise StepError(
                    "number_registered_elsewhere",
                    f"{ctx.number_e164} is already registered on ElevenLabs outside this "
                    "workspace, so ElevenLabs won't import it again.",
                    "Remove it from the other ElevenLabs workspace or account. If you don't know "
                    "of one, ask ElevenLabs support to release it (quote the request ID under "
                    "Show the API call), or pick another number.",
                ) from exc
            number_id, reused = str(pick(created, "phone_number_id", "id")), False
        ctx.state["partner_number_id"] = number_id
        return StepOutcome(
            object=CreatedObject(
                side="partner",
                type="Phone number",
                id=number_id,
                label=ctx.number_e164,
                console_link=f"{DASHBOARD}/phone-numbers",
                reused=reused,
            ),
            note="ElevenLabs registered the Vobiz trunk (TCP) with the number."
            if ctx.outbound
            else None,
        )

    def _number_id(self, ctx: PartnerContext) -> str:
        number_id = ctx.state.get("partner_number_id")
        if not number_id:
            raise StepError(
                "missing_partner_number",
                "The number isn't on ElevenLabs yet.",
                "Retry step 2.3 first.",
            )
        return str(number_id)

    async def attach_agent(self, ctx: PartnerContext) -> StepOutcome:
        await self._client.request(
            "PATCH",
            f"/v1/convai/phone-numbers/{self._number_id(ctx)}",
            json={"agent_id": ctx.agent_id},
        )
        return StepOutcome(note="One agent answers inbound calls and places outbound ones.")

    async def inbound_address(self, ctx: PartnerContext) -> str:
        return sip_host(self.region)

    async def cross_check(self, ctx: PartnerContext) -> list[Mismatch]:
        number_id = self._number_id(ctx)
        num = await self._client.request(
            "GET", f"/v1/convai/phone-numbers/{number_id}", allow_404=True
        )
        if not isinstance(num, dict):
            return [Mismatch("partner", "phone number", ctx.number_e164, "missing", "2.3")]
        mismatches: list[Mismatch] = []
        agent = pick(num.get("assigned_agent"), "agent_id") or num.get("agent_id")
        if agent != ctx.agent_id:
            mismatches.append(
                Mismatch("partner", "assigned agent", ctx.agent_id, str(agent or "none"), "2.4")
            )
        if ctx.outbound and ctx.trunk_domain:
            trunk = pick(num, "outbound_trunk", "outbound_trunk_config") or {}
            address = pick(trunk, "address")
            if not address or _host(address) != bare_host(ctx.trunk_domain):
                mismatches.append(
                    Mismatch(
                        "partner",
                        "outbound trunk address",
                        ctx.trunk_domain,
                        str(address or "none"),
                        "2.3",
                    )
                )
            username = pick(trunk.get("credentials"), "username") or pick(trunk, "username")
            if username is not None and username != ctx.sip_username:
                mismatches.append(
                    Mismatch("partner", "SIP username", str(ctx.sip_username), str(username), "2.3")
                )
            transport = pick(trunk, "transport")
            if transport is not None and str(transport).lower() != TRANSPORT:
                mismatches.append(
                    Mismatch(
                        "partner", "outbound trunk transport", "TCP", str(transport).upper(), "2.3"
                    )
                )
        return mismatches

    async def remove_number(self, ctx: PartnerContext) -> None:
        number_id = ctx.state.get("partner_number_id")
        if not number_id:
            # A lost response can leave a number we never got the ID of.
            found = await self._find_number(ctx.number_e164)
            if found is not None and found.get("label") == ctx.name:
                number_id = pick(found, "phone_number_id", "id")
        if number_id:
            await self._client.request(
                "DELETE", f"/v1/convai/phone-numbers/{number_id}", allow_404=True
            )

    async def remove_trunk(self, ctx: PartnerContext) -> None:
        """ElevenLabs keeps the trunk on the number, so removing the number removed it."""

    async def place_test_call(self, ctx: PartnerContext, to_number: str) -> dict[str, Any]:
        body = await self._client.request(
            "POST",
            "/v1/convai/sip-trunk/outbound-call",
            json={
                "agent_id": ctx.agent_id,
                "agent_phone_number_id": self._number_id(ctx),
                "to_number": to_number,
            },
        )
        if isinstance(body, dict) and body.get("success") is False:
            raise ApiError(
                side="partner",
                method="POST",
                path="/v1/convai/sip-trunk/outbound-call",
                status=None,
                message=str(body.get("message") or "The call wasn't placed."),
            )
        return {"call_id": pick(body, "sip_call_id", "conversation_id"), "status": "initiated"}


def _same_number(value: Any, e164: str) -> bool:
    try:
        return value is not None and to_e164(str(value)) == e164
    except FormatError:
        return False


def _host(value: Any) -> str:
    try:
        return bare_host(str(value))
    except FormatError:
        return str(value)
