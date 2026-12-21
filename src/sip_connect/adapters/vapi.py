"""Vapi adapter.

Steps 2.1 and 2.2 are one POST /credential (provider byo-sip-trunk): a gateway for the Vobiz
trunk domain with outboundAuthenticationPlan, plus an inbound gateway per Vobiz signaling IP.
Steps 2.3 and 2.4 are one POST /phone-number (provider byo-phone-number) with credentialId and
assistantId. The inbound address is <credential_id>.sip.vapi.ai (EU: .sip.eu.vapi.ai).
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
from sip_connect.formats import FormatError, bare_host, to_e164

DASHBOARD = "https://dashboard.vapi.ai"


class VapiAdapter(PartnerAdapter):
    key = "vapi"
    display_name = "Vapi"
    key_fields = (
        KeyField("api_key", "Vapi private API key", True, f"{DASHBOARD}/org/api-keys"),
        KeyField("region", "Region", False, choices=("us", "eu")),
    )
    regions = ("us", "eu")

    def __init__(
        self,
        *,
        api_key: str,
        region: str | None,
        us_base: str,
        eu_base: str,
        timeout: float,
        transport: httpx.AsyncBaseTransport | None = None,
    ) -> None:
        self.region = (region or "us").lower()
        if self.region not in self.regions:
            raise StepError("bad_region", f"Vapi has no {region!r} region.", "Pick US or EU.")
        self._client = ApiClient(
            side="partner",
            base_url=eu_base if self.region == "eu" else us_base,
            headers={"Authorization": f"Bearer {api_key}"},
            timeout=timeout,
            transport=transport,
        )

    async def aclose(self) -> None:
        await self._client.aclose()

    async def list_agents(self) -> list[Agent]:
        body = await self._client.request("GET", "/assistant", params={"limit": 1000})
        return [
            Agent(id=str(obj["id"]), name=str(obj.get("name") or obj["id"]))
            for obj in items(body)
            if obj.get("id")
        ]

    # 2.1 / 2.2 ------------------------------------------------------------------------

    def _credential_body(self, ctx: PartnerContext) -> dict[str, Any]:
        gateways: list[dict[str, Any]] = []
        body: dict[str, Any] = {"name": ctx.name}
        if ctx.outbound or "trunk_domain" in ctx.state:
            domain, username, password = ctx.require_trunk_login()
            gateways.append(
                {"ip": bare_host(domain), "inboundEnabled": False, "outboundProtocol": "udp"}
            )
            body["outboundAuthenticationPlan"] = {
                "authUsername": username,
                "authPassword": password,
            }
        if ctx.inbound:
            gateways += [{"ip": ip, "outboundEnabled": False} for ip in ctx.require_signaling_ips()]
        body["gateways"] = gateways
        return body

    async def _find_credential(self, name: str) -> str | None:
        for obj in items(await self._client.request("GET", "/credential")):
            if obj.get("name") == name and obj.get("provider") == "byo-sip-trunk":
                return str(obj["id"])
        return None

    async def _upsert_credential(self, ctx: PartnerContext) -> CreatedObject:
        body = self._credential_body(ctx)
        existing = ctx.state.get("partner_trunk_id") or await self._find_credential(ctx.name)
        if existing:
            # PATCH so a re-run carries a rotated password and the current IP list.
            await self._client.request("PATCH", f"/credential/{existing}", json=body)
            credential_id, reused = str(existing), True
        else:
            created = await self._client.request(
                "POST", "/credential", json={"provider": "byo-sip-trunk", **body}
            )
            credential_id, reused = str(pick(created, "id")), False
        ctx.state["partner_trunk_id"] = credential_id
        ctx.state["vapi_inbound_gateways"] = ctx.inbound
        return CreatedObject(
            side="partner",
            type="SIP trunk credential",
            id=credential_id,
            label=ctx.name,
            console_link=f"{DASHBOARD}/settings/integrations",
            reused=reused,
        )

    async def register_trunk(self, ctx: PartnerContext) -> StepOutcome:
        obj = await self._upsert_credential(ctx)
        note = "One call also set an inbound gateway per Vobiz IP." if ctx.inbound else None
        return StepOutcome(object=obj, note=note)

    async def allow_vobiz(self, ctx: PartnerContext) -> StepOutcome:
        if ctx.state.get("partner_trunk_id") and ctx.state.get("vapi_inbound_gateways"):
            return StepOutcome(note="Done in step 2.1: one inbound gateway per Vobiz IP.")
        return StepOutcome(object=await self._upsert_credential(ctx))

    # 2.3 / 2.4 ------------------------------------------------------------------------

    def _credential_id(self, ctx: PartnerContext) -> str:
        credential_id = ctx.state.get("partner_trunk_id")
        if not credential_id:
            raise StepError(
                "missing_partner_trunk",
                "The Vapi SIP trunk credential isn't set up yet.",
                "Retry step 2.1 (or 2.2 for inbound only) first.",
            )
        return str(credential_id)

    async def _find_number(self, number: str) -> dict[str, Any] | None:
        body = await self._client.request("GET", "/phone-number", params={"limit": 1000})
        return next((o for o in items(body) if _same_number(o.get("number"), number)), None)

    async def _adopt_or_refuse(
        self, ctx: PartnerContext, found: dict[str, Any], credential_id: str
    ) -> str | None:
        """Handle the number already being in this Vapi account. Returns a note if adopted."""
        number_id = str(found["id"])
        if found.get("credentialId") == credential_id:
            return None
        if not str(found.get("name") or "").startswith(f"vobiz-connect-{self.key}-"):
            # Someone added it by hand or for another setup: don't take it over silently.
            raise StepError(
                "number_in_your_account",
                f"{ctx.number_e164} is already in this Vapi account (phone number "
                f"{number_id}), set up outside Vobiz Connect.",
                f"Delete it in the Vapi dashboard ({DASHBOARD}/phone-numbers/{number_id}), "
                "then retry this step.",
            )
        # Left behind by an earlier Vobiz Connect run whose undo history was lost.
        await self._client.request(
            "PATCH",
            f"/phone-number/{number_id}",
            json={"name": ctx.name, "credentialId": credential_id, "assistantId": ctx.agent_id},
        )
        return "Reused this number, left in Vapi by an earlier Vobiz Connect run."

    async def import_number(self, ctx: PartnerContext) -> StepOutcome:
        credential_id = self._credential_id(ctx)
        note = None
        existing: str | None = ctx.state.get("partner_number_id")
        if not existing and (found := await self._find_number(ctx.number_e164)):
            note = await self._adopt_or_refuse(ctx, found, credential_id)
            existing = str(found["id"])
        if existing:
            number_id, reused = str(existing), True
        else:
            created = await self._client.request(
                "POST",
                "/phone-number",
                json={
                    "provider": "byo-phone-number",
                    "name": ctx.name,
                    "number": ctx.number_e164,
                    "numberE164CheckEnabled": True,
                    "credentialId": credential_id,
                    "assistantId": ctx.agent_id,
                },
            )
            number_id, reused = str(pick(created, "id")), False
        ctx.state["partner_number_id"] = number_id
        return StepOutcome(
            object=CreatedObject(
                side="partner",
                type="Phone number",
                id=number_id,
                label=ctx.number_e164,
                console_link=f"{DASHBOARD}/phone-numbers/{number_id}",
                reused=reused,
            ),
            note=note,
        )

    async def attach_agent(self, ctx: PartnerContext) -> StepOutcome:
        number_id = ctx.state.get("partner_number_id")
        if not number_id:
            raise StepError(
                "missing_partner_number", "The number isn't on Vapi yet.", "Retry step 2.3 first."
            )
        await self._client.request(
            "PATCH", f"/phone-number/{number_id}", json={"assistantId": ctx.agent_id}
        )
        return StepOutcome(note="Vapi uses one assistant for inbound and outbound calls.")

    async def inbound_address(self, ctx: PartnerContext) -> str:
        suffix = "sip.eu.vapi.ai" if self.region == "eu" else "sip.vapi.ai"
        return f"{self._credential_id(ctx)}.{suffix}"

    # 4.1 ------------------------------------------------------------------------------

    async def cross_check(self, ctx: PartnerContext) -> list[Mismatch]:
        mismatches: list[Mismatch] = []
        credential_id = self._credential_id(ctx)
        cred = await self._client.request("GET", f"/credential/{credential_id}", allow_404=True)
        if cred is None:
            return [Mismatch("partner", "SIP trunk credential", credential_id, "missing", "2.1")]
        gateway_ips = {str(g.get("ip")) for g in cred.get("gateways", []) if isinstance(g, dict)}
        if ctx.trunk_domain and bare_host(ctx.trunk_domain) not in gateway_ips:
            mismatches.append(
                Mismatch(
                    "partner",
                    "trunk gateway",
                    ctx.trunk_domain,
                    ", ".join(sorted(gateway_ips)) or "none",
                    "2.1",
                )
            )
        if ctx.sip_username:
            actual = pick(cred.get("outboundAuthenticationPlan"), "authUsername")
            if actual != ctx.sip_username:
                mismatches.append(
                    Mismatch("partner", "SIP username", ctx.sip_username, str(actual), "2.1")
                )
        if ctx.inbound:
            missing = sorted(set(ctx.signaling_ips) - gateway_ips)
            if missing:
                mismatches.append(
                    Mismatch(
                        "partner",
                        "Vobiz signaling IPs",
                        ", ".join(ctx.signaling_ips),
                        f"missing {', '.join(missing)}",
                        "2.2",
                    )
                )
        number_id = ctx.state.get("partner_number_id")
        num = await self._client.request("GET", f"/phone-number/{number_id}", allow_404=True)
        if num is None:
            mismatches.append(
                Mismatch("partner", "phone number", ctx.number_e164, "missing", "2.3")
            )
            return mismatches
        if num.get("credentialId") != credential_id:
            mismatches.append(
                Mismatch(
                    "partner", "number's trunk", credential_id, str(num.get("credentialId")), "2.3"
                )
            )
        if num.get("assistantId") != ctx.agent_id:
            mismatches.append(
                Mismatch(
                    "partner",
                    "number's assistant",
                    ctx.agent_id,
                    str(num.get("assistantId")),
                    "2.4",
                )
            )
        return mismatches

    # Undo -----------------------------------------------------------------------------

    # A lost response can leave an object we never got the ID of, so fall back to its name.

    async def remove_number(self, ctx: PartnerContext) -> None:
        number_id = ctx.state.get("partner_number_id")
        if not number_id:
            body = await self._client.request("GET", "/phone-number")
            number_id = next((o["id"] for o in items(body) if o.get("name") == ctx.name), None)
        if number_id:
            await self._client.request("DELETE", f"/phone-number/{number_id}", allow_404=True)

    async def remove_trunk(self, ctx: PartnerContext) -> None:
        credential_id = ctx.state.get("partner_trunk_id") or await self._find_credential(ctx.name)
        if credential_id:
            await self._client.request("DELETE", f"/credential/{credential_id}", allow_404=True)

    async def place_test_call(self, ctx: PartnerContext, to_number: str) -> dict[str, Any]:
        body = await self._client.request(
            "POST",
            "/call/phone",
            json={
                "assistantId": ctx.agent_id,
                "phoneNumberId": ctx.state.get("partner_number_id"),
                "customer": {"number": to_number},
            },
        )
        return {"call_id": pick(body, "id"), "status": pick(body, "status")}


def _same_number(value: Any, e164: str) -> bool:
    try:
        return value is not None and to_e164(str(value)) == e164
    except FormatError:
        return False
