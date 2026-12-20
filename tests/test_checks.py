from __future__ import annotations

from sip_connect.checks import run_checks
from sip_connect.schemas import ValidateRequest
from sip_connect.steps import Direction
from tests.fakes import NUMBER, VAPI_KEY, VOBIZ_AUTH_ID, VOBIZ_TOKEN
from tests.world import request, run_to_end


def _req(**overrides) -> ValidateRequest:  # type: ignore[no-untyped-def]
    body = {
        "partner": "vapi",
        "vobiz_auth_id": VOBIZ_AUTH_ID,
        "vobiz_auth_token": VOBIZ_TOKEN,
        "partner_keys": {"api_key": VAPI_KEY},
    }
    return ValidateRequest(**(body | overrides))


async def test_keys_ok_lists_free_numbers_first_and_agents(world_factory) -> None:  # type: ignore[no-untyped-def]
    w = world_factory("vapi")
    out = await run_checks(_req(), w.orch, w.sessions)
    assert out["checks"]["0.1"]["ok"] and out["checks"]["0.2"]["ok"]
    assert "0.3" not in out["checks"]  # no number picked yet
    assert [n["free"] for n in out["numbers"]] == [True, False]
    assert out["numbers"][1]["route"] == "trunk other-trunk"
    assert out["agents"] == [{"id": "asst-1", "name": "Front desk"}]
    assert {p["side"] for p in out["plan_preview"]} == {"vobiz", "partner"}


async def test_bad_keys_fail_in_plain_words(world_factory) -> None:  # type: ignore[no-untyped-def]
    w = world_factory("vapi")
    out = await run_checks(
        _req(vobiz_auth_token="wrong", partner_keys={"api_key": "wrong"}), w.orch, w.sessions
    )
    assert out["checks"]["0.1"]["message"] == "Vobiz didn't accept this Auth ID and Token."
    assert out["checks"]["0.2"]["message"] == "Vapi rejected this key."
    assert out["numbers"] == [] and out["agents"] == []


async def test_only_entered_keys_are_checked(world_factory) -> None:  # type: ignore[no-untyped-def]
    w = world_factory("vapi")
    out = await run_checks(_req(partner_keys={}), w.orch, w.sessions)
    assert set(out["checks"]) == {"0.1"}
    assert w.partner.requests == []


async def test_preflight_warns_in_use_number_and_low_balance(world_factory) -> None:  # type: ignore[no-untyped-def]
    w = world_factory("vapi")
    w.vobiz.balance = 0.1
    out = await run_checks(_req(number="+918099999999"), w.orch, w.sessions)
    codes = [warning["code"] for warning in out["warnings"]]
    assert codes == ["number_in_use", "low_balance"]
    assert out["warnings"][0]["route"] == "trunk other-trunk"
    inbound = await run_checks(
        _req(number="+918099999999", direction=Direction.INBOUND), w.orch, w.sessions
    )
    assert [x["code"] for x in inbound["warnings"]] == ["number_in_use"]


async def test_preflight_finds_earlier_run(world_factory) -> None:  # type: ignore[no-untyped-def]
    w = world_factory("vapi")
    w.partner.fail[("POST", "/phone-number")] = 400
    conn, _ = await run_to_end(w, request())
    out = await run_checks(_req(number=NUMBER), w.orch, w.sessions)
    [earlier] = out["warnings"]
    assert earlier["code"] == "earlier_run" and earlier["connection_id"] == conn.id


async def test_unknown_number_and_partner(world_factory) -> None:  # type: ignore[no-untyped-def]
    w = world_factory("vapi")
    out = await run_checks(_req(number="+15550000000"), w.orch, w.sessions)
    assert out["checks"]["0.3"]["code"] == "number_missing"
    out = await run_checks(_req(partner="nope"), w.orch, w.sessions)
    assert out["checks"]["0.2"]["code"] == "unknown_partner"
