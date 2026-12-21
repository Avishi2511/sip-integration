"""Builds adapters from user-supplied keys."""

from __future__ import annotations

from typing import Any

import httpx

from sip_connect.adapters.base import PartnerAdapter, StepError
from sip_connect.adapters.elevenlabs import ElevenLabsAdapter
from sip_connect.adapters.retell import RetellAdapter
from sip_connect.adapters.vapi import VapiAdapter
from sip_connect.adapters.vobiz import VobizAdapter
from sip_connect.config import Settings

PARTNERS: dict[str, type[PartnerAdapter]] = {
    VapiAdapter.key: VapiAdapter,
    RetellAdapter.key: RetellAdapter,
    ElevenLabsAdapter.key: ElevenLabsAdapter,
}


def partner_class(partner: str) -> type[PartnerAdapter]:
    try:
        return PARTNERS[partner]
    except KeyError:
        raise StepError(
            "unknown_partner",
            f"{partner!r} isn't supported yet.",
            f"Supported partners: {', '.join(PARTNERS)}.",
        ) from None


def _require(keys: dict[str, Any], name: str, label: str) -> str:
    value = str(keys.get(name) or "").strip()
    if not value:
        raise StepError("missing_key", f"{label} is required.", f"Paste your {label}.")
    return value


def build_partner(
    partner: str,
    keys: dict[str, Any],
    settings: Settings,
    transport: httpx.AsyncBaseTransport | None = None,
) -> PartnerAdapter:
    cls = partner_class(partner)
    if cls is VapiAdapter:
        return VapiAdapter(
            api_key=_require(keys, "api_key", "Vapi private API key"),
            region=keys.get("region"),
            us_base=settings.vapi_api_base,
            eu_base=settings.vapi_eu_api_base,
            timeout=settings.http_timeout,
            transport=transport,
        )
    if cls is ElevenLabsAdapter:
        return ElevenLabsAdapter(
            api_key=_require(keys, "api_key", "ElevenLabs API key"),
            region=keys.get("region"),
            api_base=settings.elevenlabs_api_base,
            residency_api_base=settings.elevenlabs_residency_api_base,
            timeout=settings.http_timeout,
            transport=transport,
        )
    return RetellAdapter(
        api_key=_require(keys, "api_key", "Retell API key"),
        api_base=settings.retell_api_base,
        timeout=settings.http_timeout,
        transport=transport,
    )


def build_vobiz(
    auth_id: str,
    auth_token: str,
    settings: Settings,
    transport: httpx.AsyncBaseTransport | None = None,
) -> VobizAdapter:
    return VobizAdapter(
        auth_id=_require({"v": auth_id}, "v", "Vobiz Auth ID"),
        auth_token=_require({"v": auth_token}, "v", "Vobiz Auth Token"),
        api_base=settings.vobiz_api_base,
        console_base=settings.vobiz_console_base,
        timeout=settings.http_timeout,
        transport=transport,
    )
