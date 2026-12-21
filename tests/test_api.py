from __future__ import annotations

import json
import time
from collections.abc import Iterator
from dataclasses import replace
from typing import Any

import pytest
from fastapi.testclient import TestClient

from sip_connect.api import create_app, event_stream
from sip_connect.config import Settings
from sip_connect.orchestrator import Transports
from sip_connect.ratelimit import RateLimiter
from tests.fakes import (
    NUMBER,
    NUMBER_RAW,
    VAPI_KEY,
    VOBIZ_AUTH_ID,
    VOBIZ_TOKEN,
    FakeVapi,
    FakeVobiz,
)


@pytest.fixture
def fakes() -> tuple[FakeVobiz, FakeVapi]:
    return FakeVobiz(), FakeVapi()


@pytest.fixture
def client(settings: Settings, fakes: tuple[FakeVobiz, FakeVapi]) -> Iterator[TestClient]:
    vobiz, vapi = fakes
    app = create_app(settings, Transports(vobiz=vobiz.transport(), partner=vapi.transport()))
    with TestClient(app) as test_client:
        yield test_client


def connect_body(**overrides: Any) -> dict[str, Any]:
    return {
        "partner": "vapi",
        "vobiz_auth_id": VOBIZ_AUTH_ID,
        "vobiz_auth_token": VOBIZ_TOKEN,
        "partner_keys": {"api_key": VAPI_KEY},
        "number": NUMBER_RAW,
        "agent_id": "asst-1",
        "agent_name": "Front desk",
    } | overrides


def wait_for_state(client: TestClient, run_id: str, *states: str) -> dict[str, Any]:
    deadline = time.monotonic() + 10
    while time.monotonic() < deadline:
        body = client.get(f"/runs/{run_id}").json()
        if body["state"] in states:
            return body  # type: ignore[no-any-return]
        time.sleep(0.02)
    raise AssertionError(f"run {run_id} never reached {states}")


def test_index_and_partners(client: TestClient) -> None:
    assert "<" in client.get("/?partner=retell").text
    data = client.get("/partners").json()
    assert data["vobiz_console"] == "https://console.vobiz.test"
    partners = {p["key"]: p for p in data["partners"]}
    assert set(partners) == {"vapi", "retell", "elevenlabs"}
    assert partners["elevenlabs"]["regions"] == ["global", "eu", "in"]
    assert partners["vapi"]["regions"] == ["us", "eu"]


def test_validate(client: TestClient) -> None:
    body = client.post(
        "/connect/validate",
        json={
            "partner": "vapi",
            "vobiz_auth_id": VOBIZ_AUTH_ID,
            "vobiz_auth_token": VOBIZ_TOKEN,
            "partner_keys": {"api_key": VAPI_KEY},
            "number": NUMBER,
        },
    ).json()
    assert (
        body["checks"]["0.1"]["ok"] and body["checks"]["0.2"]["ok"] and body["checks"]["0.3"]["ok"]
    )


def test_connect_flow_end_to_end(client: TestClient, fakes: tuple[FakeVobiz, FakeVapi]) -> None:
    created = client.post("/connections", json=connect_body())
    assert created.status_code == 201
    ids = created.json()
    log = wait_for_state(client, ids["run_id"], "connected", "failed")
    assert log["state"] == "connected"
    assert next(s["step"] for s in log["steps"]) == "1.1"
    assert VOBIZ_TOKEN not in json.dumps(log)

    summary = client.get(f"/connections/{ids['connection_id']}").json()
    assert summary["state"] == "connected" and len(summary["call_paths"]) == 2

    # Keys weren't saved, so Disconnect asks for them again.
    refused = client.request("DELETE", f"/connections/{ids['connection_id']}")
    assert refused.status_code == 409 and refused.json()["code"] == "keys_needed"
    gone = client.request(
        "DELETE",
        f"/connections/{ids['connection_id']}",
        json={"vobiz_auth_token": VOBIZ_TOKEN, "partner_keys": {"api_key": VAPI_KEY}},
    )
    assert gone.status_code == 202
    wait_for_state(client, ids["run_id"], "undone")
    vobiz, vapi = fakes
    assert vobiz.trunks == {} and vapi.credentials == {}


def test_failed_step_retry_and_undo(client: TestClient, fakes: tuple[FakeVobiz, FakeVapi]) -> None:
    _, vapi = fakes
    vapi.fail[("POST", "/phone-number")] = 400
    run_id = client.post("/connections", json=connect_body()).json()["run_id"]
    log = wait_for_state(client, run_id, "failed")
    [failed] = [s for s in log["steps"] if s["status"] == "failed"]
    assert failed["step"] == "2.3" and failed["error"]["code"] == "partner_import_rejected"
    assert failed["calls"][-1]["code"] == 400

    assert client.post(f"/runs/{run_id}/retry").status_code == 202
    wait_for_state(client, run_id, "connected")
    assert client.post(f"/runs/{run_id}/retry").status_code == 409  # only failed runs


def test_unknown_ids_and_bad_input(client: TestClient) -> None:
    assert client.get("/runs/nope").status_code == 404
    assert client.get("/runs/nope/events").status_code == 404
    assert client.get("/connections/nope").status_code == 404
    assert client.post("/connections", json=connect_body(partner="nope")).status_code == 422
    assert client.post("/connections", json=connect_body(number="12")).status_code == 422
    missing = client.post("/connections", json={"partner": "vapi"})
    assert missing.status_code == 422


def test_test_call_requires_confirmation(client: TestClient) -> None:
    ids = client.post("/connections", json=connect_body(save_keys=True)).json()
    wait_for_state(client, ids["run_id"], "connected")
    url = f"/connections/{ids['connection_id']}/test-call"
    assert (
        client.post(url, json={"direction": "outbound", "to_number": "+14155550100"}).status_code
        == 422
    )
    placed = client.post(
        url, json={"direction": "outbound", "to_number": "+14155550100", "confirm": True}
    )
    assert placed.json()["status"] == "placed"


def test_rate_limit(settings: Settings, fakes: tuple[FakeVobiz, FakeVapi]) -> None:
    vobiz, vapi = fakes
    app = create_app(
        replace(settings, rate_limit=1),
        Transports(vobiz=vobiz.transport(), partner=vapi.transport()),
    )
    with TestClient(app) as client:
        first = client.post("/connections", json=connect_body()).json()
        wait_for_state(client, first["run_id"], "connected")
        again = client.post("/connections", json=connect_body())
        assert again.status_code == 429 and again.json()["code"] == "rate_limited"


def test_rate_limiter_window() -> None:
    limiter = RateLimiter(limit=2, window_seconds=60)
    assert limiter.allow("a", "k") and limiter.allow("a", "k")
    assert not limiter.allow("a", "other")
    assert limiter.allow("b", "other")


async def test_event_stream_replays_snapshot_then_live(world_factory) -> None:  # type: ignore[no-untyped-def]
    from tests.world import request

    w = world_factory("vapi")
    _, run = w.orch.start(request())
    await w.orch.wait(run.id)
    disconnected = False

    async def is_disconnected() -> bool:
        return disconnected

    stream = event_stream(w.orch, w.bus, run.id, is_disconnected, heartbeat=0.01)
    events = [json.loads((await anext(stream))[6:]) for _ in range(12)]
    assert events[0]["type"] == "run" and events[0]["state"] == "connected"
    assert [e["step"] for e in events[1:]] == run.plan
    assert await anext(stream) == ": keep-alive\n\n"
    w.bus.publish(run.id, {"type": "run", "run_id": run.id, "state": "undone"})
    assert json.loads((await anext(stream))[6:])["state"] == "undone"
    with pytest.raises(StopAsyncIteration):
        await anext(stream)


def test_number_held_by_another_partner_account_is_explained() -> None:
    from sip_connect.adapters.http import ApiError
    from sip_connect.errors import describe

    exc = ApiError(
        side="partner",
        method="POST",
        path="/phone-number",
        status=400,
        message="Phone number +918012345678 already in use by another org.",
    )
    error = describe(exc, step="2.3", partner="Vapi")
    assert error["code"] == "number_registered_elsewhere"
    assert "another Vapi account" in error["message"]
    assert "E.164" not in error["hint"]
