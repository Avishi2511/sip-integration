"""Vobiz REST adapter: credentials, trunks, origination URIs, numbers and CDRs.

Written to the Vobiz OpenAPI spec (https://www.vobiz.ai/openapi.json) and checked against a live
account (Dec 2026). All paths are under /Account/{auth_id}; auth is X-Auth-ID / X-Auth-Token.

  * Numbers: GET /numbers -> {"items": [{"e164", "trunk_group_id", ...}]}.
    POST /numbers/{e164}/assign {trunk_group_id} links a number; DELETE on the same path unlinks
    it. The number goes in the path URL-encoded (%2B for +).
  * Balance: GET /balance -> {"balances": [{"available_balance", ...}]}.
  * Credentials: POST /credentials, PUT|DELETE /credentials/{id}; listed account-wide at
    GET /trunks/credentials. There is no GET for one credential. Usernames allow only letters,
    digits and underscores.
  * Origination URIs: POST /origination-uris, PUT|DELETE /origination-uris/{id}; listed at
    GET /trunks/origination-uris, with the target in `uri` and the name in `description`. There is
    no GET for one URI, and neither create nor update can set the target's transport or change
    the target, so a changed target means delete and re-create.
  * Trunks: GET|POST /trunks ({"meta", "objects"}, limit/offset), GET|PUT|DELETE /trunks/{id}.
    PUT attaches credential_uuid / primary_uri_uuid when create didn't (PRD risk).
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any
from urllib.parse import quote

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
        sip_uri=str(pick(obj, "uri", "sip_uri") or ""),
        transport=str(transport).lower() if transport else None,
    )


def same_sip_target(a: str | None, b: str | None) -> bool:
    """Vobiz may store a URI with or without the sip: scheme; compare the targets."""

    def norm(v: str | None) -> str:
        v = (v or "").strip().lower()
        for scheme in ("sips:", "sip:"):
            v = v.removeprefix(scheme)
        return v

    return norm(a) == norm(b)


def sip_username(name: str) -> str:
    """Vobiz SIP usernames allow only letters, digits and underscores."""
    return "".join(c if c.isalnum() else "_" for c in name)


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

    @staticmethod
    def _number_path(number: str) -> str:
        e164 = number if number.startswith("+") else f"+{number}"
        return f"/numbers/{quote(e164, safe='')}/assign"

    async def assign_number(self, number: str, trunk_group_id: str) -> None:
        await self._client.request(
            "POST", self._number_path(number), json={"trunk_group_id": trunk_group_id}
        )

    async def unassign_number(self, number: str) -> None:
        await self._client.request("DELETE", self._number_path(number), allow_404=True)

    async def recent_cdrs(self) -> list[dict[str, Any]]:
        return items(await self._client.request("GET", "/cdr/recent"), "data", "cdrs")

    async def _list_all(self, path: str) -> list[dict[str, Any]]:
        """Collections paged with limit/offset and a {"meta": {"total"}, "objects"} envelope."""
        out: list[dict[str, Any]] = []
        offset = 0
        while True:
            body = await self._client.request("GET", path, params={"limit": 100, "offset": offset})
            page = items(body, "objects")
            out += page
            total = pick(pick(body, "meta") if isinstance(body, dict) else None, "total")
            offset += len(page)
            if not page or total is None or offset >= int(total):
                return out

    # Credentials --------------------------------------------------------------------------

    async def find_credential(self, username: str) -> str | None:
        for obj in await self._list_all("/trunks/credentials"):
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
            "PUT", f"/credentials/{credential_id}", json={"password": password}
        )

    async def delete_credential(self, credential_id: str) -> None:
        await self._client.request("DELETE", f"/credentials/{credential_id}", allow_404=True)

    # Trunks -------------------------------------------------------------------------------

    async def find_trunk(self, name: str, direction: str) -> VobizTrunk | None:
        for obj in await self._list_all("/trunks"):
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
        return (
            await self.attach_to_trunk(
                trunk.id, credential_uuid=credential_uuid, primary_uri_uuid=primary_uri_uuid
            )
            or trunk
        )

    async def attach_to_trunk(
        self,
        trunk_id: str,
        *,
        credential_uuid: str | None = None,
        primary_uri_uuid: str | None = None,
    ) -> VobizTrunk | None:
        """Read the trunk back and PUT whichever attachment didn't stick (PRD risk)."""
        trunk = await self.get_trunk(trunk_id)
        if trunk is None:
            return None
        fix: dict[str, str] = {}
        if credential_uuid and trunk.credential_uuid != credential_uuid:
            fix["credential_uuid"] = credential_uuid
        if primary_uri_uuid and trunk.primary_uri_uuid != primary_uri_uuid:
            fix["primary_uri_uuid"] = primary_uri_uuid
        if fix:
            await self._client.request("PUT", f"/trunks/{trunk_id}", json=fix)
            trunk = await self.get_trunk(trunk_id)
        return trunk

    async def delete_trunk(self, trunk_id: str) -> None:
        await self._client.request("DELETE", f"/trunks/{trunk_id}", allow_404=True)

    # Origination URIs ---------------------------------------------------------------------

    async def find_origination_uri(self, name: str) -> OriginationUri | None:
        for obj in await self._list_all("/trunks/origination-uris"):
            if pick(obj, "description", "name") == name:
                return _uri(obj)
        return None

    async def get_origination_uri(self, uri_id: str) -> OriginationUri | None:
        """There is no GET for one URI, so it is found in the list."""
        for obj in await self._list_all("/trunks/origination-uris"):
            if str(pick(obj, "id", "uri_uuid")) == uri_id:
                return _uri(obj)
        return None

    async def create_origination_uri(self, name: str, sip_uri: str) -> str:
        # The spec's create body is name/sip_uri/priority; its object (and a docs page) use
        # uri/description. Send both spellings so either reading works.
        body = await self._client.request(
            "POST",
            "/origination-uris",
            json={
                "name": name,
                "description": name,
                "sip_uri": sip_uri,
                "uri": sip_uri,
                "priority": 1,
            },
        )
        return _object_id(body, "uri_uuid")

    async def delete_origination_uri(self, uri_id: str) -> None:
        await self._client.request("DELETE", f"/origination-uris/{uri_id}", allow_404=True)
