"""Server-side orchestrator: runs a connection's plan, saves after every step, retries and undoes.

Rules (PRD, "Failure handling"): save before moving on; look before creating; a timeout or 5xx
is an unknown outcome, read before retrying; hold the SIP password only for the retry window;
never touch what we didn't create.
"""

from __future__ import annotations

import asyncio
import logging
import time
from collections.abc import AsyncIterator, Awaitable, Callable
from contextlib import asynccontextmanager
from dataclasses import dataclass
from datetime import datetime
from typing import Any

import httpx
from sqlalchemy import select

from sip_connect import analytics
from sip_connect.adapters.base import PartnerAdapter, PartnerContext, StepError
from sip_connect.adapters.http import ApiError, CallRecord, current_calls, pick
from sip_connect.adapters.registry import build_partner, build_vobiz, partner_class
from sip_connect.adapters.vobiz import VobizAdapter, sip_username
from sip_connect.config import Settings
from sip_connect.db import SessionFactory, as_utc
from sip_connect.errors import describe, describe_test_call
from sip_connect.events import EventBus
from sip_connect.formats import FormatError, new_connection_id, new_run_id, object_name, to_e164
from sip_connect.models import (
    Connection,
    ConnectionState,
    Run,
    RunState,
    StepResult,
    StepStatus,
    utcnow,
)
from sip_connect.schemas import ConnectRequest, KeysIn, RetryRequest, TestCallRequest
from sip_connect.secret_store import (
    RETRY_WINDOW,
    SecretStore,
    keys_secret_id,
    sip_password_secret_id,
)
from sip_connect.step_runner import StepRunner
from sip_connect.steps import (
    STEPS,
    TEST_CALL_STATUS,
    TEST_CALL_WHY,
    Direction,
    build_plan,
    fill,
)

log = logging.getLogger(__name__)


class OrchestratorError(Exception):
    """A request the orchestrator can't act on, explained for the user."""

    def __init__(self, code: str, message: str, hint: str | None = None, status: int = 409):
        super().__init__(message)
        self.code = code
        self.message = message
        self.hint = hint
        self.status = status


@dataclass(frozen=True)
class Transports:
    """Injected HTTP transports (tests use in-memory fakes)."""

    vobiz: httpx.AsyncBaseTransport | None = None
    partner: httpx.AsyncBaseTransport | None = None


# Undo order: the reverse of the build, number first so no caller reaches a half-removed path.
UNDO_ORDER = ("3.3", "3.2", "3.1", "2.3", "2.1", "1.2", "1.1")
UNDO_COPY = {
    "3.3": "Unlinking {number} from the inbound trunk…",
    "3.2": "Deleting the inbound trunk on Vobiz…",
    "3.1": "Deleting the forwarding address on Vobiz…",
    "2.3": "Removing {number} from {partner}…",
    "2.1": "Removing the Vobiz trunk from {partner}…",
    "1.2": "Deleting the outbound trunk on Vobiz…",
    "1.1": "Deleting the SIP login on Vobiz…",
}
INBOUND_TEST_POLL_SECONDS = 5.0
INBOUND_TEST_TIMEOUT_SECONDS = 300.0


class Orchestrator:
    def __init__(
        self,
        settings: Settings,
        sessions: SessionFactory,
        secret_store: SecretStore,
        bus: EventBus,
        *,
        transports: Transports | None = None,
        trunk_busy_delays: tuple[float, ...] = (2, 5, 10, 20, 30),
        inbound_poll_seconds: float = INBOUND_TEST_POLL_SECONDS,
        inbound_timeout_seconds: float = INBOUND_TEST_TIMEOUT_SECONDS,
    ) -> None:
        self.settings = settings
        self._sessions = sessions
        self._secrets = secret_store
        self._bus = bus
        self.transports = transports or Transports()
        self._trunk_busy_delays = trunk_busy_delays
        self._inbound_poll = inbound_poll_seconds
        self._inbound_timeout = inbound_timeout_seconds
        self._tasks: dict[str, asyncio.Task[None]] = {}

    # Adapters and keys --------------------------------------------------------------------

    @asynccontextmanager
    async def adapters(
        self, vobiz_auth_id: str, keys: dict[str, Any], partner: str
    ) -> AsyncIterator[tuple[VobizAdapter, PartnerAdapter]]:
        vobiz = build_vobiz(
            vobiz_auth_id, keys["vobiz_auth_token"], self.settings, self.transports.vobiz
        )
        try:
            adapter = build_partner(
                partner, keys["partner_keys"], self.settings, self.transports.partner
            )
        except BaseException:
            await vobiz.aclose()
            raise
        try:
            yield vobiz, adapter
        finally:
            await vobiz.aclose()
            await adapter.aclose()

    def _keys(self, conn: Connection, override: KeysIn | None = None) -> dict[str, Any]:
        stored = self._secrets.get(keys_secret_id(conn.id)) or {}
        if override is not None and (override.vobiz_auth_token or override.partner_keys):
            if override.vobiz_auth_token:
                stored["vobiz_auth_token"] = override.vobiz_auth_token
            if override.partner_keys:
                stored["partner_keys"] = override.partner_keys
            self._store_keys(conn, stored)
        if not stored.get("vobiz_auth_token") or not stored.get("partner_keys"):
            raise OrchestratorError(
                "keys_needed",
                "Your keys are no longer held for this connection.",
                "Re-enter your Vobiz Auth Token and partner key to continue.",
            )
        return stored

    def _store_keys(self, conn: Connection, keys: dict[str, Any]) -> None:
        ttl = None if conn.keys_saved else RETRY_WINDOW
        self._secrets.put(keys_secret_id(conn.id), keys, ttl)

    def forget_keys(self, connection_id: str) -> None:
        with self._sessions.begin() as session:
            conn = self._get_connection(session, connection_id)
            conn.keys_saved = False
        self._secrets.delete(keys_secret_id(connection_id))

    # Lookups ------------------------------------------------------------------------------

    @staticmethod
    def _get_connection(session: Any, connection_id: str) -> Connection:
        conn = session.get(Connection, connection_id)
        if conn is None:
            raise OrchestratorError("not_found", "No such connection.", status=404)
        return conn  # type: ignore[no-any-return]

    @staticmethod
    def _get_run(session: Any, run_id: str) -> Run:
        run = session.get(Run, run_id)
        if run is None:
            raise OrchestratorError("not_found", "No such run.", status=404)
        return run  # type: ignore[no-any-return]

    def _latest_run(self, session: Any, connection_id: str) -> Run:
        run = session.scalars(
            select(Run).where(Run.connection_id == connection_id).order_by(Run.started_at.desc())
        ).first()
        if run is None:
            raise OrchestratorError("not_found", "This connection has no runs.", status=404)
        return run  # type: ignore[no-any-return]

    def _context(self, conn: Connection, run: Run) -> PartnerContext:
        password = self._secrets.get(sip_password_secret_id(conn.id))
        return PartnerContext(
            name=object_name(conn.partner, conn.id),
            number_e164=conn.number,
            agent_id=conn.agent_id,
            direction=Direction(conn.direction),
            region=conn.region,
            signaling_ips=self.settings.vobiz_signaling_ips,
            state=dict(run.context or {}),
            sip_password=password["password"] if password else None,
        )

    def _fill_values(self, conn: Connection, state: dict[str, Any]) -> dict[str, str]:
        return {
            "partner": partner_class(conn.partner).display_name,
            "number": conn.number,
            "agent": conn.agent_name or conn.agent_id,
            **{k: str(v) for k, v in state.items() if isinstance(v, str)},
        }

    # Start --------------------------------------------------------------------------------

    def start(self, req: ConnectRequest) -> tuple[Connection, Run]:
        adapter_cls = partner_class(req.partner)
        try:
            number = to_e164(req.number)
        except FormatError as exc:
            raise OrchestratorError("bad_number", str(exc), status=422) from exc
        if req.region and adapter_cls.regions and req.region.lower() not in adapter_cls.regions:
            raise OrchestratorError(
                "bad_region",
                f"{adapter_cls.display_name} has no {req.region!r} region.",
                status=422,
            )
        plan = build_plan(
            req.direction,
            needs_outbound_trunk_for_inbound=adapter_cls.needs_outbound_trunk_for_inbound,
        )
        with self._sessions.begin() as session:
            conn = None
            if req.resume_connection_id:
                conn = self._get_connection(session, req.resume_connection_id)
                if conn.vobiz_auth_id != req.vobiz_auth_id or conn.partner != req.partner:
                    raise OrchestratorError("not_found", "No such connection.", status=404)
                if conn.state in (ConnectionState.RUNNING, ConnectionState.CONNECTED):
                    raise OrchestratorError(
                        "already_active", "That connection is already running or connected."
                    )
            if conn is None:
                conn = Connection(
                    id=new_connection_id(), vobiz_auth_id=req.vobiz_auth_id, partner=req.partner
                )
                session.add(conn)
            conn.number = number
            conn.agent_id = req.agent_id
            conn.agent_name = req.agent_name
            conn.direction = req.direction.value
            conn.region = req.region.lower() if req.region else None
            conn.state = ConnectionState.RUNNING
            conn.keys_saved = req.save_keys
            context: dict[str, Any] = {}
            if req.confirm_move_route:
                context["confirmed_route"] = req.confirm_move_route
            run = Run(
                id=new_run_id(),
                connection_id=conn.id,
                plan=plan,
                current_step=plan[0],
                state=RunState.RUNNING,
                context=context,
            )
            session.add(run)
        self._store_keys(
            conn,
            {"vobiz_auth_token": req.vobiz_auth_token, "partner_keys": req.partner_keys},
        )
        analytics.track(
            "connect_started",
            partner=req.partner,
            direction=req.direction.value,
            region=conn.region,
        )
        log.info("Starting run %s for connection %s (%s)", run.id, conn.id, req.partner)
        self._launch(run.id, self._execute(run.id))
        return conn, run

    def _launch(self, run_id: str, coro: Awaitable[None]) -> None:
        async def wrapper() -> None:
            try:
                await coro
            finally:
                self._tasks.pop(run_id, None)

        self._tasks[run_id] = asyncio.get_running_loop().create_task(wrapper())

    async def wait(self, run_id: str) -> None:
        """Wait for the run's background work to finish (used by tests and shutdown)."""
        task = self._tasks.get(run_id)
        if task is not None:
            await asyncio.shield(task)

    # Execute ------------------------------------------------------------------------------

    async def _execute(self, run_id: str) -> None:
        with self._sessions.begin() as session:
            run = self._get_run(session, run_id)
            conn = self._get_connection(session, run.connection_id)
        try:
            keys = self._keys(conn)
        except OrchestratorError as exc:
            self._fail(
                run_id,
                str(run.current_step),
                {"code": exc.code, "message": exc.message, "hint": exc.hint},
            )
            return
        try:
            async with self.adapters(conn.vobiz_auth_id, keys, conn.partner) as (vobiz, partner):
                ctx = self._context(conn, run)
                runner = StepRunner(
                    connection_id=conn.id,
                    ctx=ctx,
                    vobiz=vobiz,
                    partner=partner,
                    plan=list(run.plan),
                    secret_store=self._secrets,
                )
                start = run.plan.index(run.current_step) if run.current_step else 0
                for key in run.plan[start:]:
                    if self._cancel_requested(run_id):
                        log.info("Run %s cancelled before step %s", run_id, key)
                        return
                    if not await self._execute_step(run_id, conn, key, runner):
                        return
        except StepError as exc:  # raised while building adapters, e.g. a bad region
            self._fail(run_id, str(run.current_step), describe(exc, step="", partner=""))
            return
        except Exception:
            log.exception("Run %s stopped on an internal error", run_id)
            self._fail(
                run_id,
                str(run.current_step),
                {
                    "code": "internal_error",
                    "message": "Something went wrong on our side.",
                    "hint": "Retry this step; nothing is created twice.",
                },
            )
            return
        self._finish(run_id)

    def _cancel_requested(self, run_id: str) -> bool:
        with self._sessions.begin() as session:
            return bool(self._get_run(session, run_id).cancel_requested)

    async def _execute_step(
        self, run_id: str, conn: Connection, key: str, runner: StepRunner
    ) -> bool:
        with self._sessions.begin() as session:
            run = self._get_run(session, run_id)
            run.current_step = key
            result = self._upsert_result(session, run_id, key)
            result.status = StepStatus.RUNNING
            result.error = None
            result.note = None
            result.object = None
            result.calls = []
        self._publish_step(run_id, conn, key, runner.ctx.state)

        calls: list[CallRecord] = []
        token = current_calls.set(calls)
        started = time.monotonic()
        partner_name = runner.partner.display_name
        try:
            outcome = await runner.run(key)
        except (StepError, ApiError) as exc:
            error = describe(exc, step=key, partner=partner_name)
            log.warning("Run %s step %s failed: %s", run_id, key, error["code"])
            self._save_context(run_id, runner.ctx.state)
            self._fail(run_id, key, error, calls=calls, started=started)
            return False
        finally:
            current_calls.reset(token)

        duration = int((time.monotonic() - started) * 1000)
        last = calls[-1] if calls else None
        with self._sessions.begin() as session:
            run = self._get_run(session, run_id)
            run.context = dict(runner.ctx.state)  # save before moving on
            result = self._upsert_result(session, run_id, key)
            result.status = outcome.status
            result.object = outcome.object.as_dict() if outcome.object else None
            result.note = outcome.note
            result.calls = [c.as_dict() for c in calls]
            result.response_code = last.code if last else None
            result.request_id = last.request_id if last else None
            result.duration_ms = duration
        analytics.track(
            "step_finished",
            partner=conn.partner,
            step=key,
            status=outcome.status,
            duration_ms=duration,
            error_code=None,
            partner_status=last.code if last else None,
        )
        self._publish_step(run_id, conn, key, runner.ctx.state)
        return True

    @staticmethod
    def _upsert_result(session: Any, run_id: str, key: str) -> StepResult:
        result = session.scalars(
            select(StepResult).where(StepResult.run_id == run_id, StepResult.step == key)
        ).first()
        if result is None:
            result = StepResult(run_id=run_id, step=key, status=StepStatus.RUNNING, calls=[])
            session.add(result)
        return result  # type: ignore[no-any-return]

    def _save_context(self, run_id: str, state: dict[str, Any]) -> None:
        with self._sessions.begin() as session:
            self._get_run(session, run_id).context = dict(state)

    def _fail(
        self,
        run_id: str,
        key: str,
        error: dict[str, Any],
        *,
        calls: list[CallRecord] | None = None,
        started: float | None = None,
    ) -> None:
        duration = int((time.monotonic() - started) * 1000) if started else None
        with self._sessions.begin() as session:
            run = self._get_run(session, run_id)
            run.state = RunState.FAILED
            conn = self._get_connection(session, run.connection_id)
            conn.state = ConnectionState.FAILED
            if key in STEPS:
                result = self._upsert_result(session, run_id, key)
                result.status = StepStatus.FAILED
                result.error = error
                if calls is not None:
                    result.calls = [c.as_dict() for c in calls]
                    result.response_code = calls[-1].code if calls else None
                    result.request_id = calls[-1].request_id if calls else None
                result.duration_ms = duration
        analytics.track(
            "step_finished",
            partner=conn.partner,
            step=key,
            status="failed",
            duration_ms=duration,
            error_code=error.get("code"),
            partner_status=error.get("status"),
        )
        if key in STEPS:
            self._publish_step(run_id, conn, key, run.context or {})
        self._publish_run(run_id, RunState.FAILED, error=error)

    def _finish(self, run_id: str) -> None:
        with self._sessions.begin() as session:
            run = self._get_run(session, run_id)
            run.state = RunState.CONNECTED
            run.current_step = None
            run.ended_at = utcnow()
            conn = self._get_connection(session, run.connection_id)
            conn.state = ConnectionState.CONNECTED
            total = int((as_utc(run.ended_at) - as_utc(run.started_at)).total_seconds() * 1000)
            retries = run.retries
        # The run is done: drop the SIP password, and the keys unless the user saved them.
        self._secrets.delete(sip_password_secret_id(conn.id))
        if not conn.keys_saved:
            self._secrets.delete(keys_secret_id(conn.id))
        analytics.track("connected", partner=conn.partner, total_duration_ms=total, retries=retries)
        log.info("Run %s connected", run_id)
        self._publish_run(run_id, RunState.CONNECTED)

    # Retry, undo, disconnect --------------------------------------------------------------

    def retry(self, run_id: str, req: RetryRequest) -> Run:
        with self._sessions.begin() as session:
            run = self._get_run(session, run_id)
            conn = self._get_connection(session, run.connection_id)
            if run.state != RunState.FAILED:
                raise OrchestratorError("not_failed", "Only a failed run can be retried.")
            undo_failed = bool((run.context or {}).get("undo_failed"))
        self._keys(conn, req)  # re-store re-entered keys, or fail early if none are held
        if undo_failed:
            self._begin_undo(run_id, str((run.context or {}).get("undo_reason", "undo")))
            return run
        with self._sessions.begin() as session:
            run = self._get_run(session, run_id)
            conn = self._get_connection(session, run.connection_id)
            context = dict(run.context or {})
            if req.from_step:
                plan = list(run.plan)
                if req.from_step not in plan or (
                    run.current_step and plan.index(req.from_step) > plan.index(run.current_step)
                ):
                    raise OrchestratorError(
                        "bad_step", f"Step {req.from_step} can't be re-run from here.", status=422
                    )
                run.current_step = req.from_step
                if req.from_step == "1.1":
                    context["rotate_login"] = True
            if req.confirm_move_route:
                context["confirmed_route"] = req.confirm_move_route
            if req.transport_confirmed:
                context["transport_confirmed"] = True
            run.context = context
            run.state = RunState.RUNNING
            run.retries += 1
            conn.state = ConnectionState.RUNNING
        self._publish_run(run_id, RunState.RUNNING)
        self._launch(run_id, self._execute(run_id))
        return run

    async def undo(self, run_id: str, keys: KeysIn | None = None, reason: str = "undo") -> Run:
        with self._sessions.begin() as session:
            run = self._get_run(session, run_id)
            conn = self._get_connection(session, run.connection_id)
            if run.state in (RunState.UNDONE, RunState.UNDOING):
                raise OrchestratorError("already_undone", "This run is already being removed.")
        self._keys(conn, keys)
        if run.state == RunState.RUNNING:
            # Cancel and undo: stop after the current step, then remove what was created.
            with self._sessions.begin() as session:
                self._get_run(session, run_id).cancel_requested = True
            await self.wait(run_id)
        self._begin_undo(run_id, reason)
        with self._sessions.begin() as session:
            return self._get_run(session, run_id)

    async def disconnect(self, connection_id: str, keys: KeysIn | None = None) -> Run:
        with self._sessions.begin() as session:
            run = self._latest_run(session, connection_id)
        return await self.undo(run.id, keys, reason="disconnect")

    def _begin_undo(self, run_id: str, reason: str) -> None:
        with self._sessions.begin() as session:
            run = self._get_run(session, run_id)
            run.state = RunState.UNDOING
            run.context = {**(run.context or {}), "undo_reason": reason, "undo_failed": False}
        self._publish_run(run_id, RunState.UNDOING)
        self._launch(run_id, self._execute_undo(run_id, reason))

    async def _execute_undo(self, run_id: str, reason: str) -> None:
        with self._sessions.begin() as session:
            run = self._get_run(session, run_id)
            conn = self._get_connection(session, run.connection_id)
        try:
            keys = self._keys(conn)
        except OrchestratorError as exc:
            self._fail_undo(
                run_id, conn, {"code": exc.code, "message": exc.message, "hint": exc.hint}
            )
            return
        removed = 0
        async with self.adapters(conn.vobiz_auth_id, keys, conn.partner) as (vobiz, partner):
            ctx = self._context(conn, run)
            actions = self._undo_actions(ctx, vobiz, partner, list(run.plan))
            values = self._fill_values(conn, ctx.state)
            for key, action in actions:
                event = {
                    "type": "undo",
                    "run_id": run_id,
                    "step": key,
                    "side": STEPS[key].side,
                    "status_line": fill(UNDO_COPY[key], values),
                }
                self._bus.publish(run_id, event | {"status": "running"})
                try:
                    if await action():
                        removed += 1
                except (StepError, ApiError) as exc:
                    error = describe(exc, step=key, partner=partner.display_name)
                    log.warning("Undo of run %s failed at %s: %s", run_id, key, error["code"])
                    self._save_context(run_id, ctx.state)
                    self._bus.publish(run_id, event | {"status": "failed", "error": error})
                    self._fail_undo(run_id, conn, error)
                    return
                self._save_context(run_id, ctx.state)
                self._bus.publish(run_id, event | {"status": "done"})
        with self._sessions.begin() as session:
            run = self._get_run(session, run_id)
            run.state = RunState.UNDONE
            run.ended_at = utcnow()
            self._get_connection(session, conn.id).state = ConnectionState.REMOVED
        self._secrets.delete(sip_password_secret_id(conn.id))
        self._secrets.delete(keys_secret_id(conn.id))
        analytics.track(reason, partner=conn.partner, objects_removed=removed, reason=reason)
        log.info("Run %s removed (%s): %d objects", run_id, reason, removed)
        self._publish_run(run_id, RunState.UNDONE)

    def _fail_undo(self, run_id: str, conn: Connection, error: dict[str, Any]) -> None:
        with self._sessions.begin() as session:
            run = self._get_run(session, run_id)
            run.state = RunState.FAILED
            run.context = {**(run.context or {}), "undo_failed": True}
            self._get_connection(session, conn.id).state = ConnectionState.FAILED
        self._publish_run(run_id, RunState.FAILED, error=error)

    def _undo_actions(
        self, ctx: PartnerContext, vobiz: VobizAdapter, partner: PartnerAdapter, plan: list[str]
    ) -> list[tuple[str, Callable[[], Awaitable[bool]]]]:
        """Reverse-order removals of only the objects named for this connection."""
        s = ctx.state

        async def unlink() -> bool:
            if not s.get("number_linked"):
                return False
            await vobiz.unassign_number(str(s.get("number_raw")))
            s["number_linked"] = False
            return True

        async def delete_trunk(state_key: str, direction: str) -> bool:
            trunk_id = s.get(state_key)
            if not trunk_id:
                found = await vobiz.find_trunk(ctx.name, direction)
                trunk_id = found.id if found else None
            if not trunk_id:
                return False
            await self._delete_trunk_when_idle(vobiz, str(trunk_id))
            s.pop(state_key, None)
            return True

        async def delete_uri() -> bool:
            uri_id = s.get("origination_uri_id")
            if not uri_id and (found := await vobiz.find_origination_uri(ctx.name)):
                uri_id = found.id
            if not uri_id:
                return False
            await vobiz.delete_origination_uri(str(uri_id))
            s.pop("origination_uri_id", None)
            return True

        async def remove_number() -> bool:
            await partner.remove_number(ctx)
            s.pop("partner_number_id", None)
            return True

        async def remove_trunk() -> bool:
            await partner.remove_trunk(ctx)
            s.pop("partner_trunk_id", None)
            return True

        async def delete_login() -> bool:
            cred_id = s.get("credential_uuid") or await vobiz.find_credential(
                str(s.get("sip_username") or sip_username(ctx.name))
            )
            if not cred_id:
                return False
            await vobiz.delete_credential(str(cred_id))
            s.pop("credential_uuid", None)
            return True

        actions: dict[str, Callable[[], Awaitable[bool]]] = {
            "3.3": unlink,
            "3.2": lambda: delete_trunk("inbound_trunk_id", "inbound"),
            "3.1": delete_uri,
            "2.3": remove_number,
            "2.1": remove_trunk,
            "1.2": lambda: delete_trunk("outbound_trunk_id", "outbound"),
            "1.1": delete_login,
        }
        # Inbound-only Vapi creates its trunk in 2.2, so partner trunk removal follows 2.2 too.
        in_plan = set(plan) | ({"2.1"} if "2.2" in plan else set())
        return [(key, actions[key]) for key in UNDO_ORDER if key in in_plan]

    async def _delete_trunk_when_idle(self, vobiz: VobizAdapter, trunk_id: str) -> None:
        """Vobiz refuses to delete a trunk with active calls (409): wait for calls to end."""
        for delay in self._trunk_busy_delays:
            try:
                await vobiz.delete_trunk(trunk_id)
                return
            except ApiError as exc:
                if exc.status != 409:
                    raise
                log.info("Trunk %s has active calls; retrying in %.0fs", trunk_id, delay)
                await asyncio.sleep(delay)
        await vobiz.delete_trunk(trunk_id)

    # Resume after restart -----------------------------------------------------------------

    def resume_incomplete(self) -> list[str]:
        """Pick up runs a restart interrupted; every step is safe to re-run."""
        with self._sessions.begin() as session:
            runs = session.scalars(
                select(Run).where(Run.state.in_([RunState.RUNNING, RunState.UNDOING]))
            ).all()
            pending = [(r.id, r.state, (r.context or {}).get("undo_reason", "undo")) for r in runs]
        for run_id, state, reason in pending:
            log.info("Resuming run %s (%s)", run_id, state)
            if state == RunState.RUNNING:
                self._launch(run_id, self._execute(run_id))
            else:
                self._launch(run_id, self._execute_undo(run_id, str(reason)))
        return [run_id for run_id, _, _ in pending]

    # Test call (4.2) ----------------------------------------------------------------------

    async def test_call(self, connection_id: str, req: TestCallRequest) -> dict[str, Any]:
        with self._sessions.begin() as session:
            conn = self._get_connection(session, connection_id)
            run = self._latest_run(session, connection_id)
        if conn.state != ConnectionState.CONNECTED:
            raise OrchestratorError("not_connected", "Test call unlocks after the cross-check.")
        direction = Direction(conn.direction)
        if req.direction == "outbound" and direction == Direction.INBOUND:
            raise OrchestratorError("wrong_direction", "This connection is inbound only.")
        if req.direction == "inbound" and direction == Direction.OUTBOUND:
            raise OrchestratorError("wrong_direction", "This connection is outbound only.")
        keys = self._keys(conn, req)
        values = self._fill_values(conn, run.context or {})

        if req.direction == "inbound":
            values["status_line"] = fill(TEST_CALL_STATUS["inbound"], values)
            self._publish_test_call(run.id, "running", values["status_line"])
            self._launch(f"{run.id}:test", self._watch_inbound(conn, run.id, keys))
            return {"status": "waiting", "status_line": values["status_line"]}

        if not req.to_number or not req.confirm:
            raise OrchestratorError(
                "confirm_needed",
                "Type the number to call and confirm it; the call is billed at normal rates.",
                status=422,
            )
        try:
            to_number = to_e164(req.to_number)
        except FormatError as exc:
            raise OrchestratorError("bad_number", str(exc), status=422) from exc
        status_line = fill(TEST_CALL_STATUS["outbound"], values | {"to_number": to_number})
        self._publish_test_call(run.id, "running", status_line)
        async with self.adapters(conn.vobiz_auth_id, keys, conn.partner) as (_, partner):
            ctx = self._context(conn, run)
            try:
                # Never auto-retried: a retried create could place a second billed call.
                result = await partner.place_test_call(ctx, to_number)
            except ApiError as exc:
                error = describe_test_call(exc.status, partner.display_name, exc.message)
                analytics.track(
                    "test_call",
                    partner=conn.partner,
                    direction="outbound",
                    result="failed",
                    hangup_cause=error["code"],
                )
                self._publish_test_call(run.id, "failed", status_line, error=error)
                return {"status": "failed", "error": error}
        analytics.track(
            "test_call",
            partner=conn.partner,
            direction="outbound",
            result="placed",
            hangup_cause=None,
        )
        self._publish_test_call(run.id, "done", status_line, result=result)
        return {"status": "placed", "call": result}

    async def _watch_inbound(self, conn: Connection, run_id: str, keys: dict[str, Any]) -> None:
        """Wait for a call to the number to show up in recent CDRs."""
        since = utcnow()
        deadline = time.monotonic() + self._inbound_timeout
        async with self.adapters(conn.vobiz_auth_id, keys, conn.partner) as (vobiz, _):
            while time.monotonic() < deadline:
                for cdr in await vobiz.recent_cdrs():
                    if _cdr_matches(cdr, conn.number, since):
                        cause = pick(cdr, "hangup_cause", "hangup_cause_name", "status")
                        ok = str(cause or "").upper() in ("", "NORMAL_CLEARING", "COMPLETED")
                        analytics.track(
                            "test_call",
                            partner=conn.partner,
                            direction="inbound",
                            result="passed" if ok else "failed",
                            hangup_cause=cause,
                        )
                        self._publish_test_call(
                            run_id,
                            "done" if ok else "failed",
                            "Your call reached the agent." if ok else "Your call didn't connect.",
                            result={"hangup_cause": cause, "duration": pick(cdr, "duration")},
                        )
                        return
                await asyncio.sleep(self._inbound_poll)
        analytics.track(
            "test_call",
            partner=conn.partner,
            direction="inbound",
            result="timeout",
            hangup_cause=None,
        )
        self._publish_test_call(run_id, "failed", "No call to your number arrived in time.")

    # Events and read models ---------------------------------------------------------------

    def _step_event(
        self,
        run_id: str,
        conn: Connection,
        key: str,
        state: dict[str, Any],
        result: StepResult | None,
    ) -> dict[str, Any]:
        spec = STEPS[key]
        values = self._fill_values(conn, state)
        last = result.calls[-1] if result and result.calls else None
        side = spec.side
        return {
            "type": "step",
            "run_id": run_id,
            "step": key,
            "phase": spec.phase,
            "side": side,
            "title": spec.title,
            "status": result.status if result else "pending",
            "status_line": fill(
                spec.done_line if result and result.status == StepStatus.DONE else spec.status_line,
                values,
            ),
            "why": fill(spec.why, values),
            "object": result.object if result else None,
            "note": result.note if result else None,
            "error": result.error if result else None,
            "api": {"method": last["method"], "path": last["path"], "code": last["code"]}
            if last
            else None,
        }

    def _publish_step(self, run_id: str, conn: Connection, key: str, state: dict[str, Any]) -> None:
        with self._sessions.begin() as session:
            result = session.scalars(
                select(StepResult).where(StepResult.run_id == run_id, StepResult.step == key)
            ).first()
            self._bus.publish(run_id, self._step_event(run_id, conn, key, state, result))

    def _publish_run(self, run_id: str, state: str, **extra: Any) -> None:
        self._bus.publish(run_id, {"type": "run", "run_id": run_id, "state": state, **extra})

    def _publish_test_call(self, run_id: str, status: str, status_line: str, **extra: Any) -> None:
        self._bus.publish(
            run_id,
            {
                "type": "test_call",
                "run_id": run_id,
                "step": "4.2",
                "status": status,
                "status_line": status_line,
                "why": TEST_CALL_WHY,
                **extra,
            },
        )

    def snapshot(self, run_id: str) -> list[dict[str, Any]]:
        """The run as events, rebuilt from saved results, for a page that connects late."""
        with self._sessions.begin() as session:
            run = self._get_run(session, run_id)
            conn = self._get_connection(session, run.connection_id)
            results = {
                r.step: r
                for r in session.scalars(select(StepResult).where(StepResult.run_id == run_id))
            }
            events = [
                {
                    "type": "run",
                    "run_id": run_id,
                    "state": run.state,
                    "connection_id": conn.id,
                    "partner": conn.partner,
                    "partner_name": partner_class(conn.partner).display_name,
                    "plan": list(run.plan),
                    "current_step": run.current_step,
                }
            ]
            events += [
                self._step_event(run_id, conn, key, run.context or {}, results.get(key))
                for key in run.plan
            ]
        return events

    def run_log(self, run_id: str) -> dict[str, Any]:
        """Everything support needs: each step's requests, response codes and timings."""
        with self._sessions.begin() as session:
            run = self._get_run(session, run_id)
            results = session.scalars(
                select(StepResult).where(StepResult.run_id == run_id).order_by(StepResult.id)
            ).all()
            return {
                "run_id": run.id,
                "connection_id": run.connection_id,
                "state": run.state,
                "plan": list(run.plan),
                "current_step": run.current_step,
                "retries": run.retries,
                "started_at": run.started_at.isoformat(),
                "ended_at": run.ended_at.isoformat() if run.ended_at else None,
                "steps": [
                    {
                        "step": r.step,
                        "status": r.status,
                        "response_code": r.response_code,
                        "request_id": r.request_id,
                        "duration_ms": r.duration_ms,
                        "object": r.object,
                        "error": r.error,
                        "note": r.note,
                        "calls": r.calls,
                    }
                    for r in results
                ],
            }

    def summary(self, connection_id: str) -> dict[str, Any]:
        """Connected screen and the downloadable JSON: every object on both sides."""
        with self._sessions.begin() as session:
            conn = self._get_connection(session, connection_id)
            run = self._latest_run(session, connection_id)
            results = session.scalars(select(StepResult).where(StepResult.run_id == run.id)).all()
            objects: dict[str, list[dict[str, Any]]] = {"vobiz": [], "partner": []}
            by_step = {r.step: r for r in results}
            for key in run.plan:
                result = by_step.get(key)
                if result and result.object:
                    objects[result.object["side"]].append({"step": key, **result.object})
            partner = partner_class(conn.partner).display_name
            agent = conn.agent_name or conn.agent_id
            direction = Direction(conn.direction)
            paths = []
            if direction != Direction.OUTBOUND:
                paths.append(f"Caller → {conn.number} → Vobiz inbound trunk → {partner} → {agent}")
            if direction != Direction.INBOUND:
                paths.append(f"{agent} → {partner} → Vobiz outbound trunk → callee")
            return {
                "connection_id": conn.id,
                "run_id": run.id,
                "state": conn.state,
                "partner": conn.partner,
                "partner_name": partner,
                "number": conn.number,
                "agent_id": conn.agent_id,
                "agent_name": conn.agent_name,
                "direction": conn.direction,
                "region": conn.region,
                "keys_saved": conn.keys_saved,
                "created_at": conn.created_at.isoformat(),
                "objects": objects,
                "call_paths": paths,
            }


def _cdr_matches(cdr: dict[str, Any], number: str, since: datetime) -> bool:
    """Assumed CDR fields: to_number/to/destination and a start time (ISO 8601)."""
    to = pick(cdr, "to_number", "to", "destination_number", "destination")
    try:
        if to is None or to_e164(str(to)) != number:
            return False
    except FormatError:
        return False
    started = pick(cdr, "start_time", "initiation_time", "answer_time")
    if not started:
        return True
    try:
        return as_utc(datetime.fromisoformat(str(started))) >= since
    except ValueError:
        return True
