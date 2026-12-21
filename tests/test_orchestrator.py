from __future__ import annotations

import asyncio

import pytest
from sqlalchemy import select

from sip_connect.events import EventBus
from sip_connect.models import Connection, Run, RunState
from sip_connect.orchestrator import Orchestrator, OrchestratorError, Transports
from sip_connect.schemas import KeysIn, RetryRequest, TestCallRequest
from sip_connect.secret_store import keys_secret_id, sip_password_secret_id
from sip_connect.steps import Direction
from tests.conftest import VOBIZ_IPS
from tests.fakes import (
    NUMBER,
    NUMBER_RAW,
    VAPI_KEY,
    VOBIZ_TOKEN,
)
from tests.world import request, run_to_end, state_of, step_statuses


async def test_vapi_both_directions_connects_end_to_end(world_factory) -> None:  # type: ignore[no-untyped-def]
    w = world_factory("vapi")
    queue = None
    conn, run = w.orch.start(request())
    queue = w.bus.subscribe(run.id)
    await w.orch.wait(run.id)
    run = state_of(w, run.id)

    assert run.state == RunState.CONNECTED
    assert set(step_statuses(w, run.id).values()) == {"done"}
    ctx = run.context
    # Vobiz side: login attached to the outbound trunk, URI to the partner, number linked last.
    assert w.vobiz.trunks[ctx["outbound_trunk_id"]]["credential_uuid"] == ctx["credential_uuid"]
    cred_id = ctx["partner_trunk_id"]
    assert w.vobiz.uris[ctx["origination_uri_id"]]["uri"] == f"sip:{cred_id}.sip.vapi.ai"
    inbound = w.vobiz.trunks[ctx["inbound_trunk_id"]]
    assert inbound["primary_uri_uuid"] == ctx["origination_uri_id"]
    assert w.vobiz.numbers[NUMBER_RAW]["trunk_group_id"] == ctx["inbound_trunk_id"]
    # Partner side: trunk domain + login, every Vobiz IP, number with the assistant.
    gateways = {g["ip"] for g in w.partner.credentials[cred_id]["gateways"]}
    assert gateways == {ctx["trunk_domain"], *VOBIZ_IPS}
    assert w.partner.numbers[ctx["partner_number_id"]]["assistantId"] == "asst-1"
    # Every object carries the connection's name.
    name = f"vobiz-connect-vapi-{conn.id}"
    assert all(t["name"] == name for t in w.vobiz.trunks.values())
    # Keys and the SIP password are dropped once the run is done.
    assert w.secrets.get(keys_secret_id(conn.id)) is None
    assert w.secrets.get(sip_password_secret_id(conn.id)) is None
    # Events stream each step and end with the run state.
    events = [queue.get_nowait() for _ in range(queue.qsize())]
    assert events[-1] == {"type": "run", "run_id": run.id, "state": "connected"}
    first = events[0]
    assert first["step"] == "1.1" and first["status"] == "running"
    assert first["status_line"] == "Creating a SIP login for your agent on Vobiz…"
    assert "Vapi" in first["why"]


async def test_retell_inbound_keeps_outbound_trunk(world_factory) -> None:  # type: ignore[no-untyped-def]
    w = world_factory("retell")
    _, run = await run_to_end(w, request("retell", direction=Direction.INBOUND))
    assert run.state == RunState.CONNECTED
    statuses = step_statuses(w, run.id)
    assert statuses["1.2"] == "done" and statuses["2.1"] == "skipped"
    assert "2.2" in statuses
    stored = w.partner.numbers[NUMBER]
    assert stored["termination_uri"] == run.context["trunk_domain"]
    assert stored["outbound_agents"] == []
    assert w.vobiz.uris[run.context["origination_uri_id"]]["uri"] == "sip:sip.retellai.com"


async def test_outbound_only_builds_no_inbound_path(world_factory) -> None:  # type: ignore[no-untyped-def]
    w = world_factory("vapi")
    _, run = await run_to_end(w, request(direction=Direction.OUTBOUND))
    assert run.state == RunState.CONNECTED
    assert run.plan == ["1.1", "1.2", "2.1", "2.3", "2.4", "2.5", "4.1"]
    assert w.vobiz.uris == {} and w.vobiz.numbers[NUMBER_RAW]["trunk_group_id"] is None
    [cred] = w.partner.credentials.values()
    assert [g["ip"] for g in cred["gateways"]] == [run.context["trunk_domain"]]


async def test_failed_step_retries_without_duplicates(world_factory) -> None:  # type: ignore[no-untyped-def]
    w = world_factory("vapi")
    w.partner.fail[("POST", "/phone-number")] = 503
    conn, run = await run_to_end(w, request())
    assert run.state == RunState.FAILED and run.current_step == "2.3"
    [failed] = [e for e in w.orch.snapshot(run.id) if e.get("status") == "failed"]
    assert failed["error"]["code"] == "unknown_outcome"
    assert failed["api"] == {"method": "POST", "path": "/phone-number", "code": 503}
    # The SIP password is held for the retry window while the run is paused.
    assert w.secrets.get(sip_password_secret_id(conn.id)) is not None

    w.orch.retry(run.id, RetryRequest())
    await w.orch.wait(run.id)
    run = state_of(w, run.id)
    assert run.state == RunState.CONNECTED and run.retries == 1
    assert len(w.partner.credentials) == 1 and len(w.partner.numbers) == 1
    assert len(w.vobiz.credentials) == 1 and len(w.vobiz.trunks) == 2


async def test_leftover_number_from_lost_run_is_adopted(world_factory) -> None:  # type: ignore[no-untyped-def]
    w = world_factory("vapi")
    # An earlier run imported the number, then its history was lost (e.g. a host restart).
    w.partner.numbers["phon-old"] = {
        "id": "phon-old",
        "name": "vobiz-connect-vapi-conn_gone",
        "number": NUMBER,
        "credentialId": "cred-gone",
        "assistantId": "asst-old",
    }
    conn, run = await run_to_end(w, request())
    assert run.state == RunState.CONNECTED
    assert list(w.partner.numbers) == ["phon-old"]
    number = w.partner.numbers["phon-old"]
    assert number["credentialId"] == run.context["partner_trunk_id"]
    assert number["assistantId"] == "asst-1"
    assert number["name"] == f"vobiz-connect-vapi-{conn.id}"


async def test_hand_added_number_is_not_taken_over(world_factory) -> None:  # type: ignore[no-untyped-def]
    w = world_factory("vapi")
    w.partner.numbers["phon-mine"] = {
        "id": "phon-mine",
        "name": "My support line",
        "number": NUMBER,
        "credentialId": "cred-other",
    }
    _, run = await run_to_end(w, request())
    assert run.state == RunState.FAILED and run.current_step == "2.3"
    [failed] = [e for e in w.orch.snapshot(run.id) if e.get("status") == "failed"]
    assert failed["error"]["code"] == "number_in_your_account"
    assert "phone-numbers/phon-mine" in failed["error"]["hint"]
    assert w.partner.numbers["phon-mine"]["credentialId"] == "cred-other"


async def test_lost_response_is_read_back_not_recreated(world_factory) -> None:  # type: ignore[no-untyped-def]
    w = world_factory("vapi")
    w.vobiz.lose[("POST", "/trunks")] = True  # created on Vobiz, response never arrives
    _, run = await run_to_end(w, request())
    assert run.state == RunState.FAILED and run.current_step == "1.2"
    w.orch.retry(run.id, RetryRequest())
    await w.orch.wait(run.id)
    run = state_of(w, run.id)
    assert run.state == RunState.CONNECTED
    outbound = [t for t in w.vobiz.trunks.values() if t["trunk_direction"] == "outbound"]
    assert len(outbound) == 1
    [one_one] = [e for e in w.orch.snapshot(run.id) if e.get("step") == "1.2"]
    assert one_one["object"]["reused"] is True


async def test_lost_login_response_rotates_password(world_factory) -> None:  # type: ignore[no-untyped-def]
    w = world_factory("vapi")
    w.vobiz.lose[("POST", "/credentials")] = True
    _, run = await run_to_end(w, request())
    assert run.state == RunState.FAILED
    w.orch.retry(run.id, RetryRequest())
    await w.orch.wait(run.id)
    assert state_of(w, run.id).state == RunState.CONNECTED
    assert len(w.vobiz.credentials) == 1


async def test_undo_removes_everything_in_reverse_order(world_factory) -> None:  # type: ignore[no-untyped-def]
    w = world_factory("vapi")
    conn, run = await run_to_end(w, request(save_keys=True))
    before_vobiz = len(w.vobiz.writes())
    await w.orch.disconnect(conn.id)
    await w.orch.wait(run.id)
    run = state_of(w, run.id)
    assert run.state == RunState.UNDONE
    assert w.vobiz.credentials == {} and w.vobiz.trunks == {} and w.vobiz.uris == {}
    assert w.partner.credentials == {} and w.partner.numbers == {}
    assert w.vobiz.numbers[NUMBER_RAW]["trunk_group_id"] is None
    vobiz_undo = w.vobiz.writes()[before_vobiz:]
    assert vobiz_undo[0] == ("DELETE", f"/numbers/+{NUMBER_RAW}/assign")  # number first
    assert vobiz_undo[-1][1].startswith("/credentials/")  # login last
    with w.sessions.begin() as session:
        assert session.get(Connection, conn.id).state == "removed"  # type: ignore[union-attr]
    assert w.secrets.get(keys_secret_id(conn.id)) is None


async def test_undo_after_failure_leaves_other_objects_alone(world_factory) -> None:  # type: ignore[no-untyped-def]
    w = world_factory("vapi")
    w.vobiz.credentials["other"] = {"credential_uuid": "other", "username": "someone-else"}
    w.partner.fail[("POST", "/phone-number")] = 400
    _, run = await run_to_end(w, request())
    assert run.state == RunState.FAILED
    await w.orch.undo(run.id)
    await w.orch.wait(run.id)
    assert state_of(w, run.id).state == RunState.UNDONE
    assert list(w.vobiz.credentials) == ["other"]
    assert w.vobiz.trunks == {} and w.partner.credentials == {}
    # The number was never linked, so it was never touched.
    assert ("DELETE", f"/numbers/+{NUMBER_RAW}/assign") not in w.vobiz.writes()


async def test_disconnect_needs_keys_when_not_saved_and_waits_for_calls(world_factory) -> None:  # type: ignore[no-untyped-def]
    w = world_factory("vapi")
    conn, run = await run_to_end(w, request())
    with pytest.raises(OrchestratorError) as info:
        await w.orch.disconnect(conn.id)
    assert info.value.code == "keys_needed"
    w.vobiz.active_calls_on.add(run.context["inbound_trunk_id"])
    keys = KeysIn(vobiz_auth_token=VOBIZ_TOKEN, partner_keys={"api_key": VAPI_KEY})
    await w.orch.disconnect(conn.id, keys)
    await w.orch.wait(run.id)
    assert state_of(w, run.id).state == RunState.UNDONE
    assert w.vobiz.trunks == {}


async def test_number_on_another_route_needs_explicit_yes(world_factory) -> None:  # type: ignore[no-untyped-def]
    w = world_factory("vapi")
    _, run = await run_to_end(w, request(number="918099999999"))
    assert run.state == RunState.FAILED and run.current_step == "3.3"
    [failed] = [e for e in w.orch.snapshot(run.id) if e.get("status") == "failed"]
    assert failed["error"]["code"] == "number_in_use"
    assert failed["error"]["route"] == "trunk other-trunk"
    assert w.vobiz.numbers["918099999999"]["trunk_group_id"] == "other-trunk"

    w.orch.retry(run.id, RetryRequest(confirm_move_route="trunk other-trunk"))
    await w.orch.wait(run.id)
    run = state_of(w, run.id)
    assert run.state == RunState.CONNECTED
    assert w.vobiz.numbers["918099999999"]["trunk_group_id"] == run.context["inbound_trunk_id"]


async def test_trunk_attachments_are_put_when_create_ignores_them(world_factory) -> None:  # type: ignore[no-untyped-def]
    """PRD risk: trunk create may not attach the login or URI; a PUT does it afterwards."""
    w = world_factory("vapi")
    w.vobiz.ignore_trunk_attach = True
    _, run = await run_to_end(w, request())
    assert run.state == RunState.CONNECTED
    ctx = run.context
    assert ("PUT", f"/trunks/{ctx['outbound_trunk_id']}") in w.vobiz.writes()
    assert w.vobiz.trunks[ctx["outbound_trunk_id"]]["credential_uuid"] == ctx["credential_uuid"]
    inbound = w.vobiz.trunks[ctx["inbound_trunk_id"]]
    assert inbound["primary_uri_uuid"] == ctx["origination_uri_id"]


async def test_cross_check_catches_login_detached_later(world_factory) -> None:  # type: ignore[no-untyped-def]
    w = world_factory("vapi")
    w.partner.fail[("POST", "/phone-number")] = 400
    _, run = await run_to_end(w, request())
    w.vobiz.trunks[run.context["outbound_trunk_id"]].pop("credential_uuid")  # changed in Console
    w.partner.fail.clear()
    w.orch.retry(run.id, RetryRequest())
    await w.orch.wait(run.id)
    run = state_of(w, run.id)
    assert run.state == RunState.FAILED and run.current_step == "4.1"
    [failed] = [e for e in w.orch.snapshot(run.id) if e.get("status") == "failed"]
    fields = {d["field"]: d for d in failed["error"]["details"]}
    assert fields["outbound trunk login"]["fix_step"] == "1.2"


async def test_retry_from_step_is_limited_to_earlier_steps(world_factory) -> None:  # type: ignore[no-untyped-def]
    w = world_factory("vapi")
    w.partner.fail[("POST", "/phone-number")] = 400
    _, run = await run_to_end(w, request())
    with pytest.raises(OrchestratorError, match="can't be re-run"):
        w.orch.retry(run.id, RetryRequest(from_step="3.1"))
    w.orch.retry(run.id, RetryRequest(from_step="1.1"))
    await w.orch.wait(run.id)
    run = state_of(w, run.id)
    assert run.state == RunState.CONNECTED
    # Re-running 1.1 rotated the login and 2.1 carried it to Vapi (one credential each side).
    assert ("PUT", f"/credentials/{run.context['credential_uuid']}") in w.vobiz.writes()
    assert len(w.partner.credentials) == 1


async def test_cancel_and_undo_while_running(world_factory) -> None:  # type: ignore[no-untyped-def]
    w = world_factory("vapi")
    _, run = w.orch.start(request())
    await w.orch.undo(run.id)
    await w.orch.wait(run.id)
    assert state_of(w, run.id).state == RunState.UNDONE
    assert w.vobiz.credentials == {} and w.vobiz.trunks == {}


async def test_resume_after_restart(world_factory, settings, sessions, secret_store) -> None:  # type: ignore[no-untyped-def]
    w = world_factory("vapi")
    w.partner.fail[("POST", "/phone-number")] = 400
    _conn, run = await run_to_end(w, request())
    with sessions.begin() as session:  # simulate a crash mid-step
        session.get(Run, run.id).state = RunState.RUNNING  # type: ignore[union-attr]
    restarted = Orchestrator(
        settings,
        sessions,
        secret_store,
        EventBus(),
        transports=Transports(vobiz=w.vobiz.transport(), partner=w.partner.transport()),
    )
    assert restarted.resume_incomplete() == [run.id]
    await restarted.wait(run.id)
    assert state_of(w, run.id).state == RunState.CONNECTED
    assert len(w.partner.numbers) == 1


async def test_resume_connection_reuses_objects(world_factory) -> None:  # type: ignore[no-untyped-def]
    w = world_factory("vapi")
    w.partner.fail[("POST", "/phone-number")] = 400
    conn, _run = await run_to_end(w, request())
    _, second = await run_to_end(w, request(resume_connection_id=conn.id))
    assert second.state == RunState.CONNECTED
    assert len(w.vobiz.credentials) == 1 and len(w.partner.credentials) == 1


async def test_outbound_test_call(world_factory) -> None:  # type: ignore[no-untyped-def]
    w = world_factory("vapi")
    conn, run = await run_to_end(w, request(save_keys=True))
    with pytest.raises(OrchestratorError, match="confirm"):
        await w.orch.test_call(
            conn.id, TestCallRequest(direction="outbound", to_number="+15550100")
        )
    result = await w.orch.test_call(
        conn.id, TestCallRequest(direction="outbound", to_number="+1 415 555 0100", confirm=True)
    )
    assert result["status"] == "placed"
    assert w.partner.calls == [
        {
            "assistantId": "asst-1",
            "phoneNumberId": run.context["partner_number_id"],
            "customer": {"number": "+14155550100"},
        }
    ]


async def test_test_call_errors_are_explained(world_factory) -> None:  # type: ignore[no-untyped-def]
    w = world_factory("vapi")
    conn, _ = await run_to_end(w, request(save_keys=True))
    w.partner.fail[("POST", "/call/phone")] = 403
    result = await w.orch.test_call(
        conn.id, TestCallRequest(direction="outbound", to_number="+14155550100", confirm=True)
    )
    assert result["status"] == "failed"
    assert "caller ID" in result["error"]["message"]


async def test_test_call_locked_until_connected(world_factory) -> None:  # type: ignore[no-untyped-def]
    w = world_factory("vapi")
    w.partner.fail[("POST", "/phone-number")] = 400
    conn, _ = await run_to_end(w, request(save_keys=True))
    with pytest.raises(OrchestratorError, match="unlocks after"):
        await w.orch.test_call(conn.id, TestCallRequest(direction="inbound"))


async def test_inbound_test_call_watches_cdrs(world_factory) -> None:  # type: ignore[no-untyped-def]
    w = world_factory("vapi")
    conn, run = await run_to_end(w, request(save_keys=True))
    queue = w.bus.subscribe(run.id)
    w.vobiz.cdrs.append({"to_number": NUMBER_RAW, "hangup_cause": "NORMAL_CLEARING"})
    assert (await w.orch.test_call(conn.id, TestCallRequest(direction="inbound")))["status"] == (
        "waiting"
    )
    await w.orch.wait(f"{run.id}:test")
    events = [queue.get_nowait() for _ in range(queue.qsize())]
    assert events[0]["status_line"] == f"Waiting for your call to {NUMBER}…"
    assert events[-1]["status"] == "done"


async def test_summary_lists_objects_and_paths(world_factory) -> None:  # type: ignore[no-untyped-def]
    w = world_factory("vapi")
    conn, run = await run_to_end(w, request())
    summary = w.orch.summary(conn.id)
    assert [o["type"] for o in summary["objects"]["vobiz"]] == [
        "SIP login",
        "Outbound trunk",
        "Origination URI",
        "Inbound trunk",
        "Number link",
    ]
    assert [o["type"] for o in summary["objects"]["partner"]] == [
        "SIP trunk credential",
        "Phone number",
    ]
    assert summary["call_paths"] == [
        f"Caller → {NUMBER} → Vobiz inbound trunk → Vapi → Front desk",
        "Front desk → Vapi → Vobiz outbound trunk → callee",
    ]
    log = w.orch.run_log(run.id)
    assert all(step["calls"] for step in log["steps"] if step["object"])
    assert "vobiz-token" not in str(log) and VAPI_KEY not in str(log)


async def test_bad_number_and_region_rejected(world_factory) -> None:  # type: ignore[no-untyped-def]
    w = world_factory("vapi")
    with pytest.raises(OrchestratorError):
        w.orch.start(request(number="12"))
    with pytest.raises(OrchestratorError):
        w.orch.start(request(region="mars"))
    with w.sessions.begin() as session:
        assert session.scalars(select(Run)).all() == []
    await asyncio.sleep(0)


async def test_undo_finds_uri_by_name_after_lost_response(world_factory) -> None:  # type: ignore[no-untyped-def]
    w = world_factory("vapi")
    w.vobiz.lose[("POST", "/origination-uris")] = True  # created, but we never learn its ID
    _, run = await run_to_end(w, request())
    assert run.state == RunState.FAILED and "origination_uri_id" not in run.context
    await w.orch.undo(run.id)
    await w.orch.wait(run.id)
    assert state_of(w, run.id).state == RunState.UNDONE
    assert w.vobiz.uris == {}
