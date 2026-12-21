"""Runs one generic step against Vobiz or the partner adapter.

Each create looks first for an object named for this connection and reuses it ("Found from an
earlier run"), so a re-run or a retry after an unknown outcome never duplicates objects.
"""

from __future__ import annotations

import logging
import secrets
from collections.abc import Awaitable, Callable

from sip_connect.adapters.base import (
    CreatedObject,
    Mismatch,
    PartnerAdapter,
    PartnerContext,
    StepError,
    StepOutcome,
)
from sip_connect.adapters.http import ApiError
from sip_connect.adapters.vobiz import (
    OriginationUri,
    VobizAdapter,
    same_sip_target,
    sip_username,
)
from sip_connect.formats import bare_host, sip_uri
from sip_connect.secret_store import RETRY_WINDOW, SecretStore, sip_password_secret_id
from sip_connect.security import generate_sip_password

log = logging.getLogger(__name__)


class StepRunner:
    def __init__(
        self,
        *,
        connection_id: str,
        ctx: PartnerContext,
        vobiz: VobizAdapter,
        partner: PartnerAdapter,
        plan: list[str],
        secret_store: SecretStore,
    ) -> None:
        self.connection_id = connection_id
        self.ctx = ctx
        self.vobiz = vobiz
        self.partner = partner
        self.plan = plan
        self._secrets = secret_store
        self._handlers: dict[str, Callable[[], Awaitable[StepOutcome]]] = {
            "1.1": self.create_sip_login,
            "1.2": self.create_outbound_trunk,
            "2.1": lambda: partner.register_trunk(ctx),
            "2.2": lambda: partner.allow_vobiz(ctx),
            "2.3": lambda: partner.import_number(ctx),
            "2.4": lambda: partner.attach_agent(ctx),
            "2.5": self.get_inbound_address,
            "3.1": self.set_forwarding_address,
            "3.2": self.create_inbound_trunk,
            "3.3": self.link_number,
            "4.1": self.cross_check,
        }

    async def run(self, key: str) -> StepOutcome:
        return await self._handlers[key]()

    @property
    def state(self) -> dict[str, object]:
        return self.ctx.state

    def _store_password(self, password: str) -> None:
        # Vobiz never returns the password again: hold it encrypted for the retry window.
        self._secrets.put(
            sip_password_secret_id(self.connection_id), {"password": password}, RETRY_WINDOW
        )
        self.ctx.sip_password = password

    # Phase 1 ------------------------------------------------------------------------------

    async def create_sip_login(self) -> StepOutcome:
        username = str(self.state.get("sip_username") or sip_username(self.ctx.name))
        rotate = bool(self.state.pop("rotate_login", False))
        cred_id = self.state.get("credential_uuid") or await self.vobiz.find_credential(username)
        reused = cred_id is not None
        if cred_id is None:
            password = generate_sip_password()
            self._store_password(password)  # before create, so a lost response keeps it
            try:
                cred_id = await self.vobiz.create_credential(username, password)
            except ApiError as exc:
                if exc.status != 409:
                    raise
                cred_id = await self.vobiz.find_credential(username)
                if cred_id is None:
                    # The username is taken by an object that isn't ours: pick a new one.
                    username = f"{sip_username(self.ctx.name)}_{secrets.token_hex(2)}"
                    cred_id = await self.vobiz.create_credential(username, password)
                else:
                    # Ours, but its password isn't the one we just generated.
                    reused = rotate = True
        note = None
        if reused and (rotate or not self.ctx.sip_password):
            password = generate_sip_password()
            self._store_password(password)
            await self.vobiz.update_credential_password(str(cred_id), password)
            note = "Found from an earlier run; the password was rotated."
        self.state.update(credential_uuid=str(cred_id), sip_username=username)
        return StepOutcome(
            object=CreatedObject(
                side="vobiz",
                type="SIP login",
                id=str(cred_id),
                label=username,
                console_link=self.vobiz.console_link("credentials", str(cred_id)),
                reused=reused,
            ),
            note=note,
        )

    async def create_outbound_trunk(self) -> StepOutcome:
        credential_uuid = self.state.get("credential_uuid")
        if not credential_uuid:
            raise StepError("missing_login", "The SIP login isn't set up yet.", "Retry step 1.1.")
        trunk_id = self.state.get("outbound_trunk_id")
        trunk = (
            await self.vobiz.get_trunk(str(trunk_id))
            if trunk_id
            else await self.vobiz.find_trunk(self.ctx.name, "outbound")
        )
        reused = trunk is not None
        if trunk is None:
            trunk = await self.vobiz.create_trunk(
                self.ctx.name, "outbound", credential_uuid=str(credential_uuid)
            )
        else:
            trunk = (
                await self.vobiz.attach_to_trunk(trunk.id, credential_uuid=str(credential_uuid))
                or trunk
            )
        self.state.update(outbound_trunk_id=trunk.id, trunk_domain=trunk.domain)
        return StepOutcome(
            object=CreatedObject(
                side="vobiz",
                type="Outbound trunk",
                id=trunk.id,
                label=trunk.domain or trunk.id,
                console_link=self.vobiz.console_link("trunks", trunk.id),
                reused=reused,
            )
        )

    # Phase 2 hand-off -------------------------------------------------------------------

    async def get_inbound_address(self) -> StepOutcome:
        address = bare_host(await self.partner.inbound_address(self.ctx))
        self.state["inbound_address"] = address
        return StepOutcome(note=address)

    # Phase 3 ------------------------------------------------------------------------------

    async def set_forwarding_address(self) -> StepOutcome:
        address = self.state.get("inbound_address")
        if not address:
            raise StepError(
                "missing_inbound_address",
                f"{self.partner.display_name}'s inbound address isn't known yet.",
                "Retry step 2.5.",
            )
        uri = sip_uri(str(address))
        current = None
        if uri_id := self.state.get("origination_uri_id"):
            current = await self.vobiz.get_origination_uri(str(uri_id))
        if current is None:
            current = await self.vobiz.find_origination_uri(self.ctx.name)
        if current is not None and not same_sip_target(current.sip_uri, uri):
            # Vobiz can't change a URI's target: replace it (3.2 re-points the trunk).
            await self.vobiz.delete_origination_uri(current.id)
            current = None
        reused = current is not None
        if current is None:
            uri_id = await self.vobiz.create_origination_uri(self.ctx.name, uri)
            current = await self.vobiz.get_origination_uri(uri_id)
        else:
            uri_id = current.id
        link = self.vobiz.console_link("origination-uris", str(uri_id))
        self.state.update(origination_uri_id=str(uri_id), origination_uri=uri)
        note = self._check_uri_transport(current, uri, link)
        return StepOutcome(
            object=CreatedObject(
                side="vobiz",
                type="Origination URI",
                id=str(uri_id),
                label=uri,
                console_link=link,
                reused=reused,
            ),
            note=note,
        )

    def _check_uri_transport(
        self, current: OriginationUri | None, uri: str, link: str
    ) -> str | None:
        """TCP/TLS partners need the URI's transport pinned in the Console until the API can set it.

        The step pauses with a deep link and the exact value; the user confirms, then retries.
        """
        wanted = self.partner.inbound_transport
        if wanted == "udp":
            return None
        if current is not None and current.transport == wanted:
            return f"Transport is {wanted.upper()}."
        if self.state.get("transport_confirmed"):
            return f"You set Transport to {wanted.upper()} in the Vobiz Console."
        raise StepError(
            "transport_needs_console",
            f"{self.partner.display_name} takes calls over {wanted.upper()}, and the Vobiz API "
            "can't set a forwarding address's transport yet.",
            f"Open the URI in the Vobiz Console, set Transport to {wanted.upper()}, then continue.",
            extra={"console_link": link, "transport": wanted.upper(), "sip_uri": uri},
        )

    async def create_inbound_trunk(self) -> StepOutcome:
        uri_id = self.state.get("origination_uri_id")
        if not uri_id:
            raise StepError(
                "missing_uri", "The forwarding address isn't set up yet.", "Retry step 3.1."
            )
        trunk_id = self.state.get("inbound_trunk_id")
        trunk = (
            await self.vobiz.get_trunk(str(trunk_id))
            if trunk_id
            else await self.vobiz.find_trunk(self.ctx.name, "inbound")
        )
        reused = trunk is not None
        if trunk is None:
            trunk = await self.vobiz.create_trunk(
                self.ctx.name, "inbound", primary_uri_uuid=str(uri_id)
            )
        else:
            trunk = (
                await self.vobiz.attach_to_trunk(trunk.id, primary_uri_uuid=str(uri_id)) or trunk
            )
        self.state["inbound_trunk_id"] = trunk.id
        return StepOutcome(
            object=CreatedObject(
                side="vobiz",
                type="Inbound trunk",
                id=trunk.id,
                label=self.ctx.name,
                console_link=self.vobiz.console_link("trunks", trunk.id),
                reused=reused,
            )
        )

    async def link_number(self) -> StepOutcome:
        trunk_id = self.state.get("inbound_trunk_id")
        if not trunk_id:
            raise StepError(
                "missing_inbound_trunk", "The inbound trunk isn't set up yet.", "Retry step 3.2."
            )
        number = await self.vobiz.find_number(self.ctx.number_e164)
        if number is None:
            raise StepError(
                "number_missing",
                f"{self.ctx.number_e164} isn't on this Vobiz account.",
                "Pick a number from your Vobiz account.",
            )
        reused = number.trunk_group_id == trunk_id
        note = None
        if not reused:
            route = number.route
            if route:
                if self.state.get("confirmed_route") != route:
                    raise StepError(
                        "number_in_use",
                        f"{self.ctx.number_e164} is linked to {route}. Move it to this agent?",
                        "Confirm the move, then retry this step.",
                        extra={"route": route},
                    )
                await self.vobiz.unassign_number(number.raw)
                note = f"Moved from {route}."
            await self.vobiz.assign_number(number.raw, str(trunk_id))
        self.state.update(number_linked=True, number_raw=number.raw)
        return StepOutcome(
            object=CreatedObject(
                side="vobiz",
                type="Number link",
                id=number.raw,
                label=f"{self.ctx.number_e164} → inbound trunk",
                console_link=self.vobiz.console_link("numbers"),
                reused=reused,
            ),
            note=note,
        )

    # Phase 4 ------------------------------------------------------------------------------

    async def cross_check(self) -> StepOutcome:
        mismatches = await self._vobiz_mismatches()
        mismatches += await self.partner.cross_check(self.ctx)
        if mismatches:
            steps = sorted({m.fix_step for m in mismatches})
            raise StepError(
                "mismatch",
                f"Values differ between Vobiz and {self.partner.display_name}.",
                f"Re-run step {', '.join(steps)}, which wrote them.",
                details=[
                    {
                        "side": m.side,
                        "field": m.field,
                        "expected": m.expected,
                        "actual": m.actual,
                        "fix_step": m.fix_step,
                    }
                    for m in mismatches
                ],
            )
        return StepOutcome(note="Every value matches on both sides.")

    async def _vobiz_mismatches(self) -> list[Mismatch]:
        found: list[Mismatch] = []
        s = self.state
        if "1.2" in self.plan:
            trunk = await self.vobiz.get_trunk(str(s.get("outbound_trunk_id")))
            if trunk is None:
                found.append(Mismatch("vobiz", "outbound trunk", "present", "missing", "1.2"))
            elif trunk.credential_uuid != s.get("credential_uuid"):
                found.append(
                    Mismatch(
                        "vobiz",
                        "outbound trunk login",
                        str(s.get("credential_uuid")),
                        str(trunk.credential_uuid or "none"),
                        "1.2",
                    )
                )
        if "3.1" in self.plan:
            uri = await self.vobiz.get_origination_uri(str(s.get("origination_uri_id")))
            if uri is None or not same_sip_target(uri.sip_uri, str(s.get("origination_uri") or "")):
                found.append(
                    Mismatch(
                        "vobiz",
                        "forwarding address",
                        str(s.get("origination_uri")),
                        uri.sip_uri if uri else "missing",
                        "3.1",
                    )
                )
            wanted = self.partner.inbound_transport
            # Only checkable when Vobiz reports the transport.
            if uri is not None and uri.transport and uri.transport != wanted:
                found.append(
                    Mismatch(
                        "vobiz",
                        "forwarding address transport",
                        wanted.upper(),
                        uri.transport.upper(),
                        "3.1",
                    )
                )
        if "3.2" in self.plan:
            trunk = await self.vobiz.get_trunk(str(s.get("inbound_trunk_id")))
            if trunk is None or trunk.primary_uri_uuid != s.get("origination_uri_id"):
                found.append(
                    Mismatch(
                        "vobiz",
                        "inbound trunk Primary URI",
                        str(s.get("origination_uri_id")),
                        str((trunk.primary_uri_uuid or "none") if trunk else "missing"),
                        "3.2",
                    )
                )
        if "3.3" in self.plan:
            number = await self.vobiz.find_number(self.ctx.number_e164)
            actual = number.trunk_group_id if number else "missing"
            if actual != s.get("inbound_trunk_id"):
                found.append(
                    Mismatch(
                        "vobiz",
                        "number's trunk",
                        str(s.get("inbound_trunk_id")),
                        str(actual or "none"),
                        "3.3",
                    )
                )
        return found
