"""Checks 0.1 to 0.3, run while the user fills the Connect form. Nothing is created here."""

from __future__ import annotations

import logging
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from typing import Any

from sqlalchemy import select

from sip_connect import analytics
from sip_connect.adapters.base import PartnerAdapter, StepError
from sip_connect.adapters.http import ApiError
from sip_connect.adapters.registry import build_partner, build_vobiz, partner_class
from sip_connect.adapters.vobiz import VobizAdapter
from sip_connect.db import SessionFactory
from sip_connect.errors import describe
from sip_connect.formats import FormatError, to_e164
from sip_connect.models import Connection, ConnectionState
from sip_connect.orchestrator import Orchestrator
from sip_connect.schemas import ValidateRequest
from sip_connect.steps import STEPS, build_plan

log = logging.getLogger(__name__)

TOP_UP_HINT = "Top up in the Vobiz Console; inbound setup can continue."


def _ok(message: str) -> dict[str, Any]:
    return {"ok": True, "message": message}


def _failed(error: dict[str, Any]) -> dict[str, Any]:
    return {"ok": False, **error}


def plan_preview(partner: str, direction: Any) -> list[dict[str, str]]:
    """What will be created on each side, computed from the plan, shown under Connect."""
    cls = partner_class(partner)
    plan = build_plan(
        direction, needs_outbound_trunk_for_inbound=cls.needs_outbound_trunk_for_inbound
    )
    return [
        {"step": key, "side": STEPS[key].side, "title": STEPS[key].title}
        for key in plan
        if STEPS[key].side != "both"
    ]


async def run_checks(
    req: ValidateRequest, orchestrator: Orchestrator, sessions: SessionFactory
) -> dict[str, Any]:
    try:
        cls = partner_class(req.partner)
    except StepError as exc:
        return {"checks": {"0.2": _failed(describe(exc, step="0.2", partner=req.partner))}}
    name = cls.display_name
    checks: dict[str, Any] = {}
    numbers: list[dict[str, Any]] = []
    agents: list[dict[str, str]] = []
    warnings: list[dict[str, Any]] = []
    vobiz_numbers: dict[str, Any] = {}

    async with _adapters(orchestrator, req, checks) as (vobiz, partner):
        if vobiz is not None:
            try:
                for n in await vobiz.list_numbers():
                    vobiz_numbers[n.e164] = n
                    numbers.append({"number": n.e164, "route": n.route, "free": n.route is None})
                numbers.sort(key=lambda n: (not n["free"], n["number"]))
                checks["0.1"] = _ok(f"Vobiz keys work; {len(numbers)} numbers found.")
            except ApiError as exc:
                checks["0.1"] = _failed(describe(exc, step="0.1", partner=name))
        if partner is not None:
            try:
                agents = [{"id": a.id, "name": a.name} for a in await partner.list_agents()]
                checks["0.2"] = _ok(f"{name} key works; {len(agents)} agents found.")
            except ApiError as exc:
                checks["0.2"] = _failed(describe(exc, step="0.2", partner=name))

        if vobiz is not None and checks.get("0.1", {}).get("ok") and req.number:
            checks["0.3"], warnings = await _preflight(
                req,
                vobiz,
                vobiz_numbers,
                sessions,
                orchestrator.settings.vobiz_low_balance_threshold,
            )

    result = "ok"
    for key, code in (("0.1", "vobiz_401"), ("0.2", "partner_401")):
        if key in checks and not checks[key]["ok"]:
            result = code if checks[key].get("code") == code else "other"
            break
    analytics.track("keys_checked", partner=req.partner, result=result)
    return {
        "checks": checks,
        "numbers": numbers,
        "agents": agents,
        "warnings": warnings,
        "key_fields": [f.__dict__ for f in cls.key_fields],
        "plan_preview": plan_preview(req.partner, req.direction),
    }


@asynccontextmanager
async def _adapters(
    orchestrator: Orchestrator, req: ValidateRequest, checks: dict[str, Any]
) -> AsyncIterator[tuple[VobizAdapter | None, PartnerAdapter | None]]:
    """Build only the adapters whose keys have been entered so far."""
    settings, transports = orchestrator.settings, orchestrator.transports
    vobiz = partner = None
    if req.vobiz_auth_id and req.vobiz_auth_token:
        vobiz = build_vobiz(req.vobiz_auth_id, req.vobiz_auth_token, settings, transports.vobiz)
    if req.partner_keys:
        try:
            partner = build_partner(req.partner, req.partner_keys, settings, transports.partner)
        except StepError as exc:
            checks["0.2"] = _failed(describe(exc, step="0.2", partner=req.partner))
    try:
        yield vobiz, partner
    finally:
        if vobiz is not None:
            await vobiz.aclose()
        if partner is not None:
            await partner.aclose()


async def _preflight(
    req: ValidateRequest,
    vobiz: VobizAdapter,
    vobiz_numbers: dict[str, Any],
    sessions: SessionFactory,
    low_balance: float,
) -> tuple[dict[str, Any], list[dict[str, Any]]]:
    warnings: list[dict[str, Any]] = []
    try:
        e164 = to_e164(req.number or "")
    except FormatError as exc:
        return _failed({"code": "bad_number", "message": str(exc)}), warnings
    number = vobiz_numbers.get(e164)
    if number is None:
        return _failed(
            {"code": "number_missing", "message": f"{e164} isn't on this Vobiz account."}
        ), warnings
    if number.route:
        warnings.append(
            {
                "code": "number_in_use",
                "route": number.route,
                "message": f"{e164} is linked to {number.route}. Move it to this agent?",
                "hint": "Confirm the move to continue; we only change it with your yes.",
            }
        )
    if req.direction != "inbound":
        try:
            balance = await vobiz.get_balance()
        except ApiError as exc:
            log.warning("Balance check failed: %s", exc)
            balance = None
        if balance is not None and balance < low_balance:
            warnings.append(
                {
                    "code": "low_balance",
                    "message": "Outbound calls need credit.",
                    "hint": TOP_UP_HINT,
                }
            )
    with sessions.begin() as session:
        earlier = session.scalars(
            select(Connection)
            .where(
                Connection.vobiz_auth_id == req.vobiz_auth_id,
                Connection.partner == req.partner,
                Connection.number == e164,
                Connection.state.in_(
                    [ConnectionState.FAILED, ConnectionState.CONNECTED, ConnectionState.RUNNING]
                ),
            )
            .order_by(Connection.created_at.desc())
        ).first()
        if earlier is not None:
            warnings.append(
                {
                    "code": "earlier_run",
                    "connection_id": earlier.id,
                    "state": earlier.state,
                    "message": f"An earlier setup for {e164} is {earlier.state}.",
                    "hint": "Resume it to reuse its objects instead of creating new ones.",
                }
            )
    return _ok("Nothing blocks the setup." if not warnings else "Review the notes below."), warnings
