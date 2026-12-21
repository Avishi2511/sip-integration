"""Orchestrator wired to fake Vobiz and partner APIs, shared across test modules."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any

import pytest

from sip_connect.config import Settings
from sip_connect.db import SessionFactory
from sip_connect.events import EventBus
from sip_connect.models import Connection, Run
from sip_connect.orchestrator import Orchestrator, Transports
from sip_connect.schemas import ConnectRequest
from sip_connect.secret_store import SecretStore
from tests.fakes import (
    ELEVENLABS_KEY,
    NUMBER_RAW,
    RETELL_KEY,
    VAPI_KEY,
    VOBIZ_AUTH_ID,
    VOBIZ_TOKEN,
    FakeElevenLabs,
    FakeRetell,
    FakeVapi,
    FakeVobiz,
)


@dataclass
class World:
    orch: Orchestrator
    vobiz: FakeVobiz
    partner: Any
    bus: EventBus
    secrets: SecretStore
    sessions: SessionFactory


@pytest.fixture
def world_factory(settings: Settings, sessions: SessionFactory, secret_store: SecretStore):  # type: ignore[no-untyped-def]
    def make(partner: str = "vapi") -> World:
        vobiz = FakeVobiz()
        fake_partner = {"vapi": FakeVapi, "retell": FakeRetell, "elevenlabs": FakeElevenLabs}[
            partner
        ]()
        bus = EventBus()
        orch = Orchestrator(
            settings,
            sessions,
            secret_store,
            bus,
            transports=Transports(vobiz=vobiz.transport(), partner=fake_partner.transport()),
            trunk_busy_delays=(0, 0),
            inbound_poll_seconds=0,
            inbound_timeout_seconds=1,
        )
        return World(orch, vobiz, fake_partner, bus, secret_store, sessions)

    return make


def request(partner: str = "vapi", **overrides: Any) -> ConnectRequest:
    body: dict[str, Any] = {
        "partner": partner,
        "vobiz_auth_id": VOBIZ_AUTH_ID,
        "vobiz_auth_token": VOBIZ_TOKEN,
        "partner_keys": {
            "api_key": {"vapi": VAPI_KEY, "retell": RETELL_KEY, "elevenlabs": ELEVENLABS_KEY}[
                partner
            ]
        },
        "number": NUMBER_RAW,
        "agent_id": {"vapi": "asst-1", "retell": "agent-1", "elevenlabs": "el-agent-1"}[partner],
        "agent_name": "Front desk",
    }
    return ConnectRequest(**(body | overrides))


async def run_to_end(w: World, req: ConnectRequest) -> tuple[Connection, Run]:
    conn, run = w.orch.start(req)
    await w.orch.wait(run.id)
    return conn, state_of(w, run.id)


def state_of(w: World, run_id: str) -> Run:
    with w.sessions.begin() as session:
        run = session.get(Run, run_id)
        assert run is not None
        return run


def step_statuses(w: World, run_id: str) -> dict[str, str]:
    return {e["step"]: e["status"] for e in w.orch.snapshot(run_id) if e["type"] == "step"}
