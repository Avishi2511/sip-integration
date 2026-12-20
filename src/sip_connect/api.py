"""HTTP API and the Connect UI.

PRD endpoints: POST /connect/validate, POST /connections, GET /runs/{id}/events (SSE),
POST /runs/{id}/retry, POST /runs/{id}/undo, POST /connections/{id}/test-call,
DELETE /connections/{id}. Read endpoints for the run log and the Connected summary are added for
support (story 7) and the Download summary action.
"""

from __future__ import annotations

import asyncio
import json
import logging
from collections.abc import AsyncIterator, Awaitable, Callable
from contextlib import asynccontextmanager
from importlib import resources
from typing import Any

from fastapi import FastAPI, Request
from fastapi.responses import HTMLResponse, JSONResponse, StreamingResponse
from fastapi.staticfiles import StaticFiles

from sip_connect import analytics
from sip_connect.adapters.base import StepError
from sip_connect.adapters.registry import PARTNERS
from sip_connect.checks import run_checks
from sip_connect.config import Settings
from sip_connect.db import make_session_factory
from sip_connect.events import EventBus
from sip_connect.logging_setup import configure_logging
from sip_connect.orchestrator import Orchestrator, OrchestratorError, Transports
from sip_connect.ratelimit import RateLimiter, key_fingerprint
from sip_connect.schemas import (
    ConnectRequest,
    KeysIn,
    RetryRequest,
    TestCallRequest,
    ValidateRequest,
)
from sip_connect.secret_store import SecretStore
from sip_connect.security import SecretBox

log = logging.getLogger(__name__)

HEARTBEAT_SECONDS = 15.0
TERMINAL_RUN_STATES = frozenset({"undone"})


def _sse(event: dict[str, Any]) -> str:
    return f"data: {json.dumps(event, default=str)}\n\n"


async def event_stream(
    orchestrator: Orchestrator,
    bus: EventBus,
    run_id: str,
    is_disconnected: Callable[[], Awaitable[bool]],
    heartbeat: float = HEARTBEAT_SECONDS,
) -> AsyncIterator[str]:
    """Snapshot from the database first, so a refresh or second device sees the same run."""
    queue = bus.subscribe(run_id)
    try:
        for event in orchestrator.snapshot(run_id):
            yield _sse(event)
        while not await is_disconnected():
            try:
                event = await asyncio.wait_for(queue.get(), timeout=heartbeat)
            except TimeoutError:
                yield ": keep-alive\n\n"
                continue
            yield _sse(event)
            if event.get("type") == "run" and event.get("state") in TERMINAL_RUN_STATES:
                return
    finally:
        bus.unsubscribe(run_id, queue)


def create_app(settings: Settings | None = None, transports: Transports | None = None) -> FastAPI:
    settings = settings or Settings.from_env()
    configure_logging(settings.log_level)
    sessions = make_session_factory(settings.database_url)
    secret_store = SecretStore(sessions, SecretBox(settings.secret_key))
    bus = EventBus()
    orchestrator = Orchestrator(settings, sessions, secret_store, bus, transports=transports)
    limiter = RateLimiter(settings.rate_limit, settings.rate_window_seconds)

    @asynccontextmanager
    async def lifespan(_: FastAPI) -> AsyncIterator[None]:
        purged = secret_store.purge_expired()
        resumed = orchestrator.resume_incomplete()
        log.info("sip-connect started: resumed %d runs, purged %d secrets", len(resumed), purged)
        yield

    app = FastAPI(title="sip-connect", lifespan=lifespan)
    app.state.orchestrator = orchestrator
    app.state.bus = bus

    @app.exception_handler(OrchestratorError)
    async def _orchestrator_error(_: Request, exc: OrchestratorError) -> JSONResponse:
        return JSONResponse(
            status_code=exc.status,
            content={"code": exc.code, "message": exc.message, "hint": exc.hint},
        )

    @app.exception_handler(StepError)
    async def _step_error(_: Request, exc: StepError) -> JSONResponse:
        return JSONResponse(
            status_code=422, content={"code": exc.code, "message": exc.message, "hint": exc.hint}
        )

    static = resources.files("sip_connect") / "static"
    app.mount("/static", StaticFiles(directory=str(static)), name="static")

    @app.get("/", response_class=HTMLResponse)
    async def index(partner: str = "vapi", entry: str = "direct") -> str:
        analytics.track("connect_viewed", partner=partner, entry_point=entry)
        return (static / "index.html").read_text(encoding="utf-8")

    @app.get("/partners")
    async def partners() -> dict[str, Any]:
        return {
            "vobiz_console": settings.vobiz_console_base,
            "partners": [
                {
                    "key": cls.key,
                    "name": cls.display_name,
                    "regions": list(cls.regions),
                    "key_fields": [f.__dict__ for f in cls.key_fields],
                }
                for cls in PARTNERS.values()
            ],
        }

    @app.post("/connect/validate")
    async def validate(req: ValidateRequest) -> dict[str, Any]:
        return await run_checks(req, orchestrator, sessions)

    @app.post("/connections", status_code=201)
    async def create_connection(req: ConnectRequest) -> dict[str, Any]:
        partner_key = req.partner_keys.get("api_key", "")
        if not limiter.allow(
            f"vobiz:{req.vobiz_auth_id}", f"partner:{key_fingerprint(partner_key)}"
        ):
            raise OrchestratorError(
                "rate_limited",
                "Too many Connect runs for this account or key.",
                "Wait a while, then try again.",
                status=429,
            )
        conn, run = orchestrator.start(req)
        return {"connection_id": conn.id, "run_id": run.id}

    @app.get("/connections/{connection_id}")
    async def connection_summary(connection_id: str) -> dict[str, Any]:
        return orchestrator.summary(connection_id)

    @app.delete("/connections/{connection_id}", status_code=202)
    async def disconnect(connection_id: str, keys: KeysIn | None = None) -> dict[str, Any]:
        run = await orchestrator.disconnect(connection_id, keys)
        return {"run_id": run.id, "state": run.state}

    @app.post("/connections/{connection_id}/forget-keys", status_code=204)
    async def forget_keys(connection_id: str) -> None:
        orchestrator.forget_keys(connection_id)

    @app.post("/connections/{connection_id}/test-call")
    async def test_call(connection_id: str, req: TestCallRequest) -> dict[str, Any]:
        return await orchestrator.test_call(connection_id, req)

    @app.get("/runs/{run_id}")
    async def run_log(run_id: str) -> dict[str, Any]:
        return orchestrator.run_log(run_id)

    @app.get("/runs/{run_id}/events")
    async def run_events(run_id: str, request: Request) -> StreamingResponse:
        orchestrator.run_log(run_id)  # 404 before the stream starts
        return StreamingResponse(
            event_stream(orchestrator, bus, run_id, request.is_disconnected),
            media_type="text/event-stream",
            headers={"Cache-Control": "no-store", "X-Accel-Buffering": "no"},
        )

    @app.post("/runs/{run_id}/retry", status_code=202)
    async def retry(run_id: str, req: RetryRequest | None = None) -> dict[str, Any]:
        orchestrator.retry(run_id, req or RetryRequest())
        return {"run_id": run_id, "state": orchestrator.run_log(run_id)["state"]}

    @app.post("/runs/{run_id}/undo", status_code=202)
    async def undo(run_id: str, keys: KeysIn | None = None) -> dict[str, Any]:
        run = await orchestrator.undo(run_id, keys)
        return {"run_id": run.id, "state": run.state}

    return app
