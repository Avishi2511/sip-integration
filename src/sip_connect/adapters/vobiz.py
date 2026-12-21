"""Vobiz REST adapter: credentials, trunks, origination URIs, numbers and CDRs.

Paths named in the PRD: GET /numbers, POST /credentials, POST /trunks, POST /origination-uris,
POST /numbers/{number}/assign, GET /cdr/recent, all under /Account/{auth_id}.

Assumptions not given by the PRD, kept here so a contract test can pin them down:
  * Auth is the X-Auth-ID / X-Auth-Token header pair.
  * Each collection is listed with GET on the collection path, and read, updated (POST) and
    deleted (DELETE) at /{collection}/{id}.
  * Confirmed against the live API (Dec 2026): GET /numbers returns {"items": [...]} with the
    number in `e164`; GET /balance returns {"balances": [...]}; GET /trunks returns
    {"objects": [...]} with trunk_id, trunk_domain, credential_uuid, primary_uri_uuid.
  * A number is unlinked with POST /numbers/{number}/unassign.
  * Response field names vary, so they are read through `pick` with the likely spellings.
  * Console links use VOBIZ_CONSOLE_BASE with the collection name as the path.
Open PRD risk: trunk create may not attach credential_uuid / primary_uri_uuid. We pass both on
create (per the OpenAPI schema) and the 4.1 cross-check reads them back.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any

import httpx

from sip_connect.adapters.http import ApiClient, items, pick
from sip_connect.formats import FormatError, to_e164


@dataclass(frozen=True)
class VobizNumber:
    raw: str
    e164: str
    trunk_group_id: str | None
    application_id: str | None

    @property
    def route(self) -> str | None:
        """The number's current route, named for the user, or None if it's free."""
        if self.trunk_group_id:
            return f"trunk {self.trunk_group_id}"
        if self.application_id:
            return f"voice app {self.application_id}"
        return None


@dataclass(frozen=True)
class OriginationUri:
    id: str
    sip_uri: str
    # The URI object carries a transport, but create can't set it (PRD risk): Vobiz infers one,
    # and TCP/TLS partners need it pinned in the Console. None when Vobiz doesn't report it.
    transport: str | None


def _uri(obj: dict[str, Any]) -> OriginationUri:
    transport = pick(obj, "transport")
    return OriginationUri(
        id=_object_id(obj, "uri_uuid"),
        sip_uri=str(pick(obj, "sip_uri") or ""),
        transport=str(transport).lower() if transport else None,
    )


@dataclass(frozen=True)
class VobizTrunk:
    id: str
    name: str
    direction: str | None
    domain: str | None
    credential_uuid: str | None
    primary_uri_uuid: str | None


def _trunk(obj: dict[str, Any]) -> VobizTrunk:
    trunk_id = str(pick(obj, "trunk_id", "trunk_group_id", "uuid", "id"))
    domain = pick(obj, "trunk_domain", "domain", "sip_domain")
    return VobizTrunk(
        id=trunk_id,
        name=str(pick(obj, "name", "trunk_name") or ""),
        direction=pick(obj, "trunk_direction", "direction"),
        # The PRD names the trunk's own address <id>.sip.vobiz.ai.
        domain=str(domain) if domain else f"{trunk_id}.sip.vobiz.ai",
        credential_uuid=pick(obj, "credential_uuid", "credential_id"),
        primary_uri_uuid=pick(obj, "primary_uri_uuid", "primary_uri_id"),
    )


def _object_id(obj: dict[str, Any] | None, *keys: str) -> str:
    value = pick(obj, *keys, "uuid", "id")
    if value is None:
        raise ValueError(f"Vobiz response has no id field among {keys}")
    return str(value)


class VobizAdapter:
    def __init__(
        self,
        *,
        auth_id: str,
        auth_token: str,
        api_base: str,
        console_base: str,
        timeout: float,
        transport: httpx.AsyncBaseTransport | None = None,
    ) -> None:
        self.auth_id = auth_id
        self._console = console_base
        self._client = ApiClient(
            side="vobiz",
            base_url=f"{api_base}/Account/{auth_id}",
            headers={"X-Auth-ID": auth_id, "X-Auth-Token": auth_token},
            timeout=timeout,
            transport=transport,
        )

    async def aclose(self) -> None:
        await self._client.aclose()

    def console_link(self, collection: str, object_id: str | None = None) -> str:
        return f"{self._console}/{collection}" + (f"/{object_id}" if object_id else "")

    # Account and numbers ------------------------------------------------------------------

    async def list_numbers(self) -> list[VobizNumber]:
        body = await self._client.request("GET", "/numbers")
        numbers = []
        for obj in items(body, "items", "numbers"):
            # Live API: {"items": [{"e164": "+91...", ...}], "page", "per_page", "total"}.
            raw = pick(obj, "e164", "number", "phone_number")
            if not raw:
                continue
            try:
                e164 = to_e164(str(raw))
            except FormatError:
                continue
            numbers.append(
                VobizNumber(
                    raw=str(raw),
                    e164=e164,
                    trunk_group_id=pick(obj, "trunk_group_id"),
                    application_id=pick(obj, "application_id", "app_id"),
                )
            )
        return numbers

    async def find_number(self, e164: str) -> VobizNumber | None:
        return next((n for n in await self.list_numbers() if n.e164 == e164), None)

    async def get_balance(self) -> float | None:
        # Live API: {"balances": [{"currency", "balance", "available_balance", ...}]}.
        body = await self._client.request("GET", "/balance")
        balances = items(body, "balances")
        value = pick(balances[0] if balances else None, "available_balance", "balance")
        try:
            return float(value) if value is not None else None
        except (TypeError, ValueError):
            return None

    async def assign_number(self, number_raw: str, trunk_group_id: str) -> None:
        await self._client.request(
            "POST", f"/numbers/{number_raw}/assign", json={"trunk_group_id": trunk_group_id}
        )

    async def unassign_number(self, number_raw: str) -> None:
        await self._client.request("POST", f"/numbers/{number_raw}/unassign", allow_404=True)

    async def recent_cdrs(self) -> list[dict[str, Any]]:
        return items(await self._client.request("GET", "/cdr/recent"), "cdrs")

    # Credentials --------------------------------------------------------------------------

    async def find_credential(self, username: str) -> str | None:
        for obj in items(await self._client.request("GET", "/credentials"), "credentials"):
            if pick(obj, "username") == username:
                return _object_id(obj, "credential_uuid")
        return None

    async def create_credential(self, username: str, password: str) -> str:
        body = await self._client.request(
            "POST", "/credentials", json={"username": username, "password": password}
        )
        return _object_id(body, "credential_uuid")

    async def update_credential_password(self, credential_id: str, password: str) -> None:
        await self._client.request(
            "POST", f"/credentials/{credential_id}", json={"password": password}
        )

    async def delete_credential(self, credential_id: str) -> None:
        await self._client.request("DELETE", f"/credentials/{credential_id}", allow_404=True)

    # Trunks -------------------------------------------------------------------------------

    async def find_trunk(self, name: str, direction: str) -> VobizTrunk | None:
        for obj in items(await self._client.request("GET", "/trunks"), "trunks"):
            trunk = _trunk(obj)
            if trunk.name == name and trunk.direction in (direction, None):
                return trunk
        return None

    async def get_trunk(self, trunk_id: str) -> VobizTrunk | None:
        body = await self._client.request("GET", f"/trunks/{trunk_id}", allow_404=True)
        return _trunk(body) if isinstance(body, dict) else None

    async def create_trunk(
        self,
        name: str,
        direction: str,
        *,
        credential_uuid: str | None = None,
        primary_uri_uuid: str | None = None,
    ) -> VobizTrunk:
        payload: dict[str, Any] = {"name": name, "trunk_direction": direction}
        if credential_uuid:
            payload["credential_uuid"] = credential_uuid
        if primary_uri_uuid:
            payload["primary_uri_uuid"] = primary_uri_uuid
        body = await self._client.request("POST", "/trunks", json=payload)
        trunk = _trunk(body or {})
        # Some create responses omit the attached IDs; we know what we sent.
        return VobizTrunk(
            id=trunk.id,
            name=name,
            direction=direction,
            domain=trunk.domain,
            credential_uuid=trunk.credential_uuid or credential_uuid,
            primary_uri_uuid=trunk.primary_uri_uuid or primary_uri_uuid,
        )

    async def delete_trunk(self, trunk_id: str) -> None:
        await self._client.request("DELETE", f"/trunks/{trunk_id}", allow_404=True)

    # Origination URIs ---------------------------------------------------------------------

    async def find_origination_uri(self, name: str) -> OriginationUri | None:
        body = await self._client.request("GET", "/origination-uris")
        for obj in items(body, "origination_uris"):
            if pick(obj, "name") == name:
                return _uri(obj)
        return None

    async def get_origination_uri(self, uri_id: str) -> OriginationUri | None:
        body = await self._client.request("GET", f"/origination-uris/{uri_id}", allow_404=True)
        return _uri(body) if isinstance(body, dict) else None

    async def create_origination_uri(self, name: str, sip_uri: str) -> str:
        body = await self._client.request(
            "POST", "/origination-uris", json={"name": name, "sip_uri": sip_uri, "priority": 1}
        )
        return _object_id(body, "uri_uuid")

    async def update_origination_uri(self, uri_id: str, sip_uri: str) -> None:
        await self._client.request("POST", f"/origination-uris/{uri_id}", json={"sip_uri": sip_uri})

    async def delete_origination_uri(self, uri_id: str) -> None:
        await self._client.request("DELETE", f"/origination-uris/{uri_id}", allow_404=True)
