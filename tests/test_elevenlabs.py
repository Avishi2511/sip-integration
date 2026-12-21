from __future__ import annotations

import pytest

from sip_connect.adapters.base import PartnerContext, StepError
from sip_connect.adapters.elevenlabs import ElevenLabsAdapter
from sip_connect.adapters.registry import build_partner
from sip_connect.config import Settings
from sip_connect.models import RunState
from sip_connect.schemas import RetryRequest, TestCallRequest
from sip_connect.steps import Direction
from tests.conftest import VOBIZ_IPS
from tests.fakes import ELEVENLABS_KEY, NUMBER, NUMBER_RAW, FakeElevenLabs
from tests.world import request, run_to_end, state_of


def _ctx(direction: Direction = Direction.BOTH) -> PartnerContext:
    return PartnerContext(
        name="vobiz-connect-elevenlabs-1",
        number_e164=NUMBER,
        agent_id="el-agent-1",
        direction=direction,
        region=None,
        signaling_ips=VOBIZ_IPS,
        state={"trunk_domain": "tr1.sip.vobiz.ai", "sip_username": "vobiz-connect-elevenlabs-1"},
        sip_password="Pw!12345678",
    )


def _adapter(settings: Settings, fake: FakeElevenLabs, region: str | None = None):  # type: ignore[no-untyped-def]
    keys = {"api_key": ELEVENLABS_KEY, "region": region} if region else {"api_key": ELEVENLABS_KEY}
    return build_partner("elevenlabs", keys, settings, fake.transport())


# Adapter -------------------------------------------------------------------------------------


async def test_import_registers_trunk_over_tcp_and_attaches_agent(settings: Settings) -> None:
    fake = FakeElevenLabs()
    el = _adapter(settings, fake)
    assert [a.name for a in await el.list_agents()] == ["Concierge"]
    ctx = _ctx()
    assert (await el.register_trunk(ctx)).status == "skipped"
    assert (await el.allow_vobiz(ctx)).status == "skipped"
    out = await el.import_number(ctx)
    [(_, _, sent)] = [r for r in fake.requests if r[:2] == ("POST", "/v1/convai/phone-numbers")]
    assert sent["provider"] == "sip_trunk" and sent["phone_number"] == NUMBER
    assert sent["outbound_trunk_config"] == {
        "address": "tr1.sip.vobiz.ai",
        "transport": "tcp",
        "media_encryption": "disabled",
        "credentials": {"username": "vobiz-connect-elevenlabs-1", "password": "Pw!12345678"},
    }
    assert out.object is not None and not out.object.reused
    await el.attach_agent(ctx)
    assert await el.inbound_address(ctx) == "sip.rtc.elevenlabs.io:5060"
    assert await el.cross_check(ctx) == []


async def test_rerun_reuses_number_and_patches_rotated_login(settings: Settings) -> None:
    fake = FakeElevenLabs()
    el = _adapter(settings, fake)
    await el.import_number(_ctx())
    again = await el.import_number(_ctx())  # state lost: found by number + label
    assert again.object is not None and again.object.reused
    assert len(fake.numbers) == 1
    assert ("PATCH", f"/v1/convai/phone-numbers/{again.object.id}") in fake.writes()


async def test_inbound_only_sends_no_outbound_trunk(settings: Settings) -> None:
    fake = FakeElevenLabs()
    el = _adapter(settings, fake)
    ctx = _ctx(Direction.INBOUND)
    ctx.state = {}
    ctx.sip_password = None
    await el.import_number(ctx)
    [(_, _, sent)] = [r for r in fake.requests if r[0] == "POST"]
    assert "outbound_trunk_config" not in sent


async def test_residency_uses_regional_api_and_sip_host(settings: Settings) -> None:
    fake = FakeElevenLabs()
    el = _adapter(settings, fake, region="IN")
    assert isinstance(el, ElevenLabsAdapter) and el.region == "in"
    await el.list_agents()
    assert fake.hosts == ["in.elevenlabs.test"]
    assert await el.inbound_address(_ctx()) == "sip.rtc.in.residency.elevenlabs.io:5060"
    with pytest.raises(StepError, match="residency"):
        _adapter(settings, fake, region="mars")


async def test_foreign_number_is_never_touched(settings: Settings) -> None:
    fake = FakeElevenLabs()
    fake.numbers["phnum_x"] = {
        "phone_number_id": "phnum_x",
        "phone_number": NUMBER,
        "label": "their own",
    }
    with pytest.raises(StepError) as info:
        await _adapter(settings, fake).import_number(_ctx())
    assert info.value.code == "number_owned_elsewhere"
    assert fake.writes() == []


async def test_cross_check_flags_agent_and_trunk(settings: Settings) -> None:
    fake = FakeElevenLabs()
    el = _adapter(settings, fake)
    ctx = _ctx()
    await el.import_number(ctx)
    await el.attach_agent(ctx)
    number = fake.numbers[ctx.state["partner_number_id"]]
    number["assigned_agent"] = {"agent_id": "other"}
    number["outbound_trunk"]["transport"] = "udp"
    fields = {m.field: m.fix_step for m in await el.cross_check(ctx)}
    assert fields == {"assigned agent": "2.4", "outbound trunk transport": "2.3"}


async def test_undo_finds_number_by_label_after_lost_response(settings: Settings) -> None:
    fake = FakeElevenLabs()
    el = _adapter(settings, fake)
    ctx = _ctx()
    await el.import_number(ctx)
    ctx.state.pop("partner_number_id")
    await el.remove_number(ctx)
    assert fake.numbers == {}


# Orchestrated runs -----------------------------------------------------------------------------


async def test_both_directions_pause_at_3_1_for_console_transport(world_factory) -> None:  # type: ignore[no-untyped-def]
    w = world_factory("elevenlabs")
    _, run = await run_to_end(w, request("elevenlabs"))
    assert run.state == RunState.FAILED and run.current_step == "3.1"
    [paused] = [e for e in w.orch.snapshot(run.id) if e.get("status") == "failed"]
    error = paused["error"]
    assert error["code"] == "transport_needs_console" and error["transport"] == "TCP"
    assert error["sip_uri"] == "sip:sip.rtc.elevenlabs.io:5060"
    assert error["console_link"].endswith(f"/origination-uris/{run.context['origination_uri_id']}")

    # The user pins TCP in the Console; on retry we read it back and continue.
    w.vobiz.uris[run.context["origination_uri_id"]]["transport"] = "tcp"
    w.orch.retry(run.id, RetryRequest())
    await w.orch.wait(run.id)
    run = state_of(w, run.id)
    assert run.state == RunState.CONNECTED
    assert len(w.vobiz.uris) == 1 and len(w.partner.numbers) == 1
    number = w.partner.numbers[run.context["partner_number_id"]]
    assert number["assigned_agent"] == {"agent_id": "el-agent-1"}
    assert number["outbound_trunk"]["address"] == run.context["trunk_domain"]
    assert w.vobiz.numbers[NUMBER_RAW]["trunk_group_id"] == run.context["inbound_trunk_id"]


async def test_user_confirmation_accepted_when_vobiz_hides_transport(world_factory) -> None:  # type: ignore[no-untyped-def]
    w = world_factory("elevenlabs")
    _, run = await run_to_end(w, request("elevenlabs"))
    w.vobiz.uris[run.context["origination_uri_id"]].pop("transport")
    w.orch.retry(run.id, RetryRequest(transport_confirmed=True))
    await w.orch.wait(run.id)
    assert state_of(w, run.id).state == RunState.CONNECTED


async def test_cross_check_catches_wrong_confirmed_transport(world_factory) -> None:  # type: ignore[no-untyped-def]
    w = world_factory("elevenlabs")
    _, run = await run_to_end(w, request("elevenlabs"))
    w.orch.retry(run.id, RetryRequest(transport_confirmed=True))  # but Vobiz still says UDP
    await w.orch.wait(run.id)
    run = state_of(w, run.id)
    assert run.state == RunState.FAILED and run.current_step == "4.1"
    [failed] = [e for e in w.orch.snapshot(run.id) if e.get("status") == "failed"]
    [detail] = failed["error"]["details"]
    assert detail == {
        "side": "vobiz",
        "field": "forwarding address transport",
        "expected": "TCP",
        "actual": "UDP",
        "fix_step": "3.1",
    }


async def test_outbound_only_needs_no_console_step(world_factory) -> None:  # type: ignore[no-untyped-def]
    w = world_factory("elevenlabs")
    conn, run = await run_to_end(
        w, request("elevenlabs", direction=Direction.OUTBOUND, save_keys=True)
    )
    assert run.state == RunState.CONNECTED
    result = await w.orch.test_call(
        conn.id, TestCallRequest(direction="outbound", to_number="+14155550100", confirm=True)
    )
    assert result["status"] == "placed"
    assert w.partner.calls == [
        {
            "agent_id": "el-agent-1",
            "agent_phone_number_id": run.context["partner_number_id"],
            "to_number": "+14155550100",
        }
    ]


async def test_disconnect_removes_both_sides(world_factory) -> None:  # type: ignore[no-untyped-def]
    w = world_factory("elevenlabs")
    conn, run = await run_to_end(w, request("elevenlabs", save_keys=True))
    w.vobiz.uris[run.context["origination_uri_id"]]["transport"] = "tcp"
    w.orch.retry(run.id, RetryRequest())
    await w.orch.wait(run.id)
    await w.orch.disconnect(conn.id)
    await w.orch.wait(run.id)
    assert state_of(w, run.id).state == RunState.UNDONE
    assert w.partner.numbers == {} and w.vobiz.trunks == {} and w.vobiz.uris == {}


async def test_number_registered_in_another_account_is_explained(settings: Settings) -> None:
    fake = FakeElevenLabs()
    fake.fail[("POST", "/v1/convai/phone-numbers")] = 409
    with pytest.raises(StepError) as info:
        await _adapter(settings, fake).import_number(_ctx())
    assert info.value.code == "number_registered_elsewhere"
    assert "outside this workspace" in info.value.message
