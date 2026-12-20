"""Retell AI adapter.

Steps 2.1 and 2.2 are done by the import call (POST /import-phone-number with termination_uri,
the trunk login, transport and weighted inbound/outbound agent lists). The import needs the
outbound trunk's address even for inbound-only use. An imported number's trunk settings can't be
edited, so a change means delete and re-import. Inbound goes to sip.retellai.com.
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
from sip_connect.adapters.http import ApiClient, items, pick
from sip_connect.formats import FormatError, bare_host

DASHBOARD = "https://dashboard.retellai.com"
INBOUND_HOST = "sip.retellai.com"
# Retell's default termination transport.
TRANSPORT = "TCP"


class RetellAdapter(PartnerAdapter):
    key = "retell"
    display_name = "Retell AI"
    needs_outbound_trunk_for_inbound = True
    key_fields = (KeyField("api_key", "Retell API key", True, f"{DASHBOARD}/settings"),)

    def __init__(
        self,
        *,
        api_key: str,
        api_base: str,
        timeout: float,
        transport: httpx.AsyncBaseTransport | None = None,
    ) -> None:
        self._client = ApiClient(
            side="partner",
            base_url=api_base,
            headers={"Authorization": f"Bearer {api_key}"},
            timeout=timeout,
            transport=transport,
        )

    async def aclose(self) -> None:
        await self._client.aclose()

    async def list_agents(self) -> list[Agent]:
        agents: dict[str, Agent] = {}
        for obj in items(await self._client.request("GET", "/list-agents")):
            agent_id = obj.get("agent_id")
            if agent_id and agent_id not in agents:  # one entry per agent, not per version
                agents[agent_id] = Agent(id=agent_id, name=str(obj.get("agent_name") or agent_id))
        return list(agents.values())

    def _agents(self, ctx: PartnerContext) -> dict[str, Any]:
        # Weighted lists whose weights total 1: we send one agent at weight 1.
        one = [{"agent_id": ctx.agent_id, "weight": 1}]
        return {
            "inbound_agents": one if ctx.inbound else [],
            "outbound_agents": one if ctx.outbound else [],
        }

    async def register_trunk(self, ctx: PartnerContext) -> StepOutcome:
        return StepOutcome(status="skipped", note="Retell registers the trunk in step 2.3.")

    async def allow_vobiz(self, ctx: PartnerContext) -> StepOutcome:
        return StepOutcome(status="skipped", note="Not needed on Retell.")

    async def _get_number(self, e164: str) -> dict[str, Any] | None:
        body = await self._client.request("GET", f"/get-phone-number/{e164}", allow_404=True)
        return body if isinstance(body, dict) else None

    async def import_number(self, ctx: PartnerContext) -> StepOutcome:
        domain, username, password = ctx.require_trunk_login()
        existing = await self._get_number(ctx.number_e164)
        reused = False
        if existing is not None:
            if existing.get("nickname") != ctx.name:
                raise StepError(
                    "number_owned_elsewhere",
                    f"{ctx.number_e164} is already on Retell, set up outside this flow.",
                    "Remove it in the Retell dashboard, or pick another number.",
                )
            if _termination_host(existing) == bare_host(domain) and (
                existing.get("sip_trunk_auth_username") == username
            ):
                reused = True
            else:
                # Trunk settings can't be edited in place: delete and re-import.
                await self._client.request(
                    "DELETE", f"/delete-phone-number/{ctx.number_e164}", allow_404=True
                )
        if not reused:
            await self._client.request(
                "POST",
                "/import-phone-number",
                json={
                    "phone_number": ctx.number_e164,
                    "termination_uri": bare_host(domain),
                    "sip_trunk_auth_username": username,
                    "sip_trunk_auth_password": password,
                    "transport": TRANSPORT,
                    "nickname": ctx.name,
                    **self._agents(ctx),
                },
            )
        ctx.state["partner_number_id"] = ctx.number_e164
        return StepOutcome(
            object=CreatedObject(
                side="partner",
                type="Phone number",
                id=ctx.number_e164,
                label=ctx.name,
                console_link=f"{DASHBOARD}/phone-numbers",
                reused=reused,
            ),
            note="Retell registered the Vobiz trunk with the number.",
        )

    async def attach_agent(self, ctx: PartnerContext) -> StepOutcome:
        if not ctx.state.get("partner_number_id"):
            raise StepError(
                "missing_partner_number", "The number isn't on Retell yet.", "Retry step 2.3 first."
            )
        await self._client.request(
            "PATCH", f"/update-phone-number/{ctx.number_e164}", json=self._agents(ctx)
        )
        return StepOutcome(note="Set as both the inbound and the outbound agent at weight 1.")

    async def inbound_address(self, ctx: PartnerContext) -> str:
        return INBOUND_HOST

    async def cross_check(self, ctx: PartnerContext) -> list[Mismatch]:
        num = await self._get_number(ctx.number_e164)
        if num is None:
            return [Mismatch("partner", "phone number", ctx.number_e164, "missing", "2.3")]
        mismatches: list[Mismatch] = []
        if ctx.trunk_domain and _termination_host(num) != bare_host(ctx.trunk_domain):
            mismatches.append(
                Mismatch(
                    "partner",
                    "termination URI",
                    ctx.trunk_domain,
                    str(num.get("termination_uri")),
                    "2.3",
                )
            )
        if ctx.sip_username and num.get("sip_trunk_auth_username") != ctx.sip_username:
            mismatches.append(
                Mismatch(
                    "partner",
                    "SIP username",
                    ctx.sip_username,
                    str(num.get("sip_trunk_auth_username")),
                    "2.3",
                )
            )
        for field, wanted in (("inbound_agents", ctx.inbound), ("outbound_agents", ctx.outbound)):
            ids = [a.get("agent_id") for a in num.get(field) or [] if isinstance(a, dict)]
            if wanted and ctx.agent_id not in ids:
                mismatches.append(
                    Mismatch(
                        "partner", field, ctx.agent_id, ", ".join(map(str, ids)) or "none", "2.4"
                    )
                )
        return mismatches

    async def remove_number(self, ctx: PartnerContext) -> None:
        if ctx.state.get("partner_number_id"):
            await self._client.request(
                "DELETE", f"/delete-phone-number/{ctx.number_e164}", allow_404=True
            )

    async def remove_trunk(self, ctx: PartnerContext) -> None:
        """Retell keeps the trunk on the number, so removing the number removed it."""

    async def place_test_call(self, ctx: PartnerContext, to_number: str) -> dict[str, Any]:
        body = await self._client.request(
            "POST",
            "/v2/create-phone-call",
            json={
                "from_number": ctx.number_e164,
                "to_number": to_number,
                "override_agent_id": ctx.agent_id,
            },
        )
        return {"call_id": pick(body, "call_id"), "status": pick(body, "call_status")}


def _termination_host(number: dict[str, Any]) -> str | None:
    value = number.get("termination_uri")
    if not value:
        return None
    try:
        return bare_host(str(value))
    except FormatError:
        return str(value)
