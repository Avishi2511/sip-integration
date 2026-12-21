from __future__ import annotations

import pytest

from sip_connect.adapters.base import PartnerContext, StepError
from sip_connect.adapters.registry import build_partner, build_vobiz
from sip_connect.adapters.retell import RetellAdapter
from sip_connect.adapters.vapi import VapiAdapter
from sip_connect.adapters.vobiz import same_sip_target, sip_username
from sip_connect.config import Settings
from sip_connect.steps import Direction
from tests.conftest import VOBIZ_IPS
from tests.fakes import (
    NUMBER,
    RETELL_KEY,
    VAPI_KEY,
    VOBIZ_AUTH_ID,
    VOBIZ_TOKEN,
    FakeRetell,
    FakeVapi,
    FakeVobiz,
)


def _ctx(direction: Direction = Direction.BOTH, **state: str) -> PartnerContext:
    base = {"trunk_domain": "tr1.sip.vobiz.ai", "sip_username": "vobiz-connect-x-1", **state}
    return PartnerContext(
        name="vobiz-connect-x-1",
        number_e164=NUMBER,
        agent_id="asst-1",
        direction=direction,
        region=None,
        signaling_ips=VOBIZ_IPS,
        state=dict(base),
        sip_password="Pw!12345678",
    )


async def test_vobiz_numbers_balance_and_objects(settings: Settings) -> None:
    fake = FakeVobiz()
    vobiz = build_vobiz(VOBIZ_AUTH_ID, VOBIZ_TOKEN, settings, fake.transport())
    numbers = {n.e164: n for n in await vobiz.list_numbers()}
    assert numbers[NUMBER].route is None
    assert numbers["+918099999999"].route == "trunk other-trunk"
    assert await vobiz.get_balance() == 50.0

    cred = await vobiz.create_credential("u1", "pw")
    assert sip_username("vobiz-connect-x-1") == "vobiz_connect_x_1"
    assert await vobiz.find_credential("u1") == cred
    trunk = await vobiz.create_trunk("t", "outbound", credential_uuid=cred)
    assert trunk.domain == f"{trunk.id}.sip.vobiz.ai" and trunk.credential_uuid == cred
    assert (await vobiz.find_trunk("t", "outbound")) == (await vobiz.get_trunk(trunk.id))
    assert await vobiz.find_trunk("t", "inbound") is None
    uri = await vobiz.create_origination_uri("u", "sip:sip.retellai.com")
    found = await vobiz.get_origination_uri(uri)
    assert found is not None and found.sip_uri == "sip:sip.retellai.com"
    assert found.transport == "udp"  # inferred by Vobiz, as the fake does
    assert same_sip_target("sip.retellai.com", "sip:sip.retellai.com")
    await vobiz.delete_trunk("missing")  # already gone is fine

    await vobiz.assign_number(NUMBER, trunk.id)
    [request] = [r for r in fake.raw_paths if r.endswith("/assign")]
    assert "/numbers/%2B" in request  # the + must be URL-encoded


async def test_vapi_happy_path_both_directions(settings: Settings) -> None:
    fake = FakeVapi()
    vapi = build_partner("vapi", {"api_key": VAPI_KEY}, settings, fake.transport())
    assert [a.id for a in await vapi.list_agents()] == ["asst-1"]
    ctx = _ctx()
    out = await vapi.register_trunk(ctx)
    cred = fake.credentials[ctx.state["partner_trunk_id"]]
    ips = {g["ip"] for g in cred["gateways"]}
    assert ips == {"tr1.sip.vobiz.ai", *VOBIZ_IPS}
    assert out.object is not None and not out.object.reused
    assert (await vapi.allow_vobiz(ctx)).note is not None  # done inside 2.1
    await vapi.import_number(ctx)
    await vapi.attach_agent(ctx)
    assert await vapi.inbound_address(ctx) == f"{ctx.state['partner_trunk_id']}.sip.vapi.ai"
    assert await vapi.cross_check(ctx) == []


async def test_vapi_rerun_reuses_objects(settings: Settings) -> None:
    fake = FakeVapi()
    vapi = build_partner("vapi", {"api_key": VAPI_KEY}, settings, fake.transport())
    ctx = _ctx()
    await vapi.register_trunk(ctx)
    await vapi.import_number(ctx)
    fresh = _ctx()  # state lost: must find by name, not create again
    again = await vapi.register_trunk(fresh)
    number = await vapi.import_number(fresh)
    assert again.object is not None and again.object.reused
    assert number.object is not None and number.object.reused
    assert len(fake.credentials) == 1 and len(fake.numbers) == 1


async def test_vapi_inbound_only_creates_credential_in_2_2(settings: Settings) -> None:
    fake = FakeVapi()
    vapi = build_partner("vapi", {"api_key": VAPI_KEY}, settings, fake.transport())
    ctx = _ctx(Direction.INBOUND)
    ctx.state = {}
    out = await vapi.allow_vobiz(ctx)
    assert out.object is not None
    cred = next(iter(fake.credentials.values()))
    assert {g["ip"] for g in cred["gateways"]} == set(VOBIZ_IPS)
    [(_, _, sent)] = [r for r in fake.requests if r[:2] == ("POST", "/credential")]
    assert "outboundAuthenticationPlan" not in sent


async def test_vapi_cross_check_finds_wrong_assistant(settings: Settings) -> None:
    fake = FakeVapi()
    vapi = build_partner("vapi", {"api_key": VAPI_KEY}, settings, fake.transport())
    ctx = _ctx()
    await vapi.register_trunk(ctx)
    await vapi.import_number(ctx)
    fake.numbers[ctx.state["partner_number_id"]]["assistantId"] = "someone-else"
    [mismatch] = await vapi.cross_check(ctx)
    assert mismatch.fix_step == "2.4" and mismatch.actual == "someone-else"


async def test_vapi_eu_region_address(settings: Settings) -> None:
    vapi = build_partner("vapi", {"api_key": "k", "region": "EU"}, settings)
    assert isinstance(vapi, VapiAdapter) and vapi.region == "eu"
    ctx = _ctx(partner_trunk_id="c1")
    assert await vapi.inbound_address(ctx) == "c1.sip.eu.vapi.ai"
    with pytest.raises(StepError):
        build_partner("vapi", {"api_key": "k", "region": "mars"}, settings)


async def test_missing_password_is_explained(settings: Settings) -> None:
    vapi = build_partner("vapi", {"api_key": VAPI_KEY}, settings, FakeVapi().transport())
    ctx = _ctx()
    ctx.sip_password = None
    with pytest.raises(StepError) as info:
        await vapi.register_trunk(ctx)
    assert info.value.code == "sip_password_expired"


async def test_retell_import_and_agents(settings: Settings) -> None:
    fake = FakeRetell()
    retell = build_partner("retell", {"api_key": RETELL_KEY}, settings, fake.transport())
    assert isinstance(retell, RetellAdapter)
    assert [a.id for a in await retell.list_agents()] == ["agent-1"]
    ctx = _ctx(Direction.INBOUND)
    ctx.agent_id = "agent-1"
    assert (await retell.register_trunk(ctx)).status == "skipped"
    await retell.import_number(ctx)
    stored = fake.numbers[NUMBER]
    assert stored["termination_uri"] == "tr1.sip.vobiz.ai"
    assert stored["transport"] == "TCP"
    assert stored["inbound_agents"] == [{"agent_id": "agent-1", "weight": 1}]
    assert stored["outbound_agents"] == []
    await retell.attach_agent(ctx)
    assert await retell.inbound_address(ctx) == "sip.retellai.com"
    assert await retell.cross_check(ctx) == []


async def test_retell_reimports_when_trunk_changed(settings: Settings) -> None:
    fake = FakeRetell()
    retell = build_partner("retell", {"api_key": RETELL_KEY}, settings, fake.transport())
    ctx = _ctx()
    await retell.import_number(ctx)
    ctx.state["trunk_domain"] = "tr9.sip.vobiz.ai"
    await retell.import_number(ctx)
    assert fake.numbers[NUMBER]["termination_uri"] == "tr9.sip.vobiz.ai"
    assert ("DELETE", f"/delete-phone-number/{NUMBER}") in fake.writes()


async def test_retell_never_touches_foreign_number(settings: Settings) -> None:
    fake = FakeRetell()
    fake.numbers[NUMBER] = {"phone_number": NUMBER, "nickname": "their-own"}
    retell = build_partner("retell", {"api_key": RETELL_KEY}, settings, fake.transport())
    with pytest.raises(StepError) as info:
        await retell.import_number(_ctx())
    assert info.value.code == "number_owned_elsewhere"
    assert fake.writes() == []


def test_unknown_partner_and_missing_key(settings: Settings) -> None:
    with pytest.raises(StepError, match="isn't supported"):
        build_partner("nope", {}, settings)
    with pytest.raises(StepError, match="required"):
        build_partner("retell", {"api_key": " "}, settings)
