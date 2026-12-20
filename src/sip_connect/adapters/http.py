"""HTTP client shared by the Vobiz and partner adapters.

Every request is recorded (method, path, status, request ID, timing) for the step's run log.
Bodies, keys and auth headers are never recorded or logged.
"""

from __future__ import annotations

import logging
import time
from contextvars import ContextVar
from dataclasses import asdict, dataclass
from typing import Any

import httpx

log = logging.getLogger(__name__)

_REQUEST_ID_HEADERS = ("x-request-id", "request-id", "x-amzn-requestid", "cf-ray")


@dataclass
class CallRecord:
    side: str
    method: str
    path: str
    code: int | None
    request_id: str | None
    ms: int

    def as_dict(self) -> dict[str, Any]:
        return asdict(self)


# The orchestrator sets a fresh list per step; adapters append to it through ApiClient.
current_calls: ContextVar[list[CallRecord] | None] = ContextVar("current_calls", default=None)


class ApiError(Exception):
    """A request to Vobiz or a partner failed.

    `unknown_outcome` is set for timeouts and 5xx on writes: the object may or may not exist, so
    the caller must read current state before retrying.
    """

    def __init__(
        self,
        *,
        side: str,
        method: str,
        path: str,
        status: int | None,
        message: str,
        unknown_outcome: bool = False,
    ) -> None:
        super().__init__(f"{side} {method} {path} -> {status}: {message}")
        self.side = side
        self.method = method
        self.path = path
        self.status = status
        self.message = message
        self.unknown_outcome = unknown_outcome


def _error_message(response: httpx.Response) -> str:
    try:
        body = response.json()
    except ValueError:
        return response.text[:300] or response.reason_phrase
    if isinstance(body, dict):
        for key in ("message", "error", "detail", "error_message", "api_id"):
            value = body.get(key)
            if isinstance(value, str) and value:
                return value[:300]
            if isinstance(value, dict | list) and value:
                return str(value)[:300]
    return str(body)[:300]


class ApiClient:
    def __init__(
        self,
        *,
        side: str,
        base_url: str,
        headers: dict[str, str],
        timeout: float,
        transport: httpx.AsyncBaseTransport | None = None,
    ) -> None:
        self.side = side
        self._client = httpx.AsyncClient(
            base_url=base_url, headers=headers, timeout=timeout, transport=transport
        )

    async def aclose(self) -> None:
        await self._client.aclose()

    async def request(
        self,
        method: str,
        path: str,
        *,
        json: Any = None,
        params: dict[str, Any] | None = None,
        allow_404: bool = False,
    ) -> Any:
        """Send a request; return the decoded JSON body, or None if empty or an allowed 404."""
        is_write = method.upper() != "GET"
        started = time.monotonic()
        try:
            response = await self._client.request(method, path, json=json, params=params)
        except httpx.TimeoutException as exc:
            self._record(method, path, None, None, started)
            raise ApiError(
                side=self.side,
                method=method,
                path=path,
                status=None,
                message="The request timed out.",
                unknown_outcome=is_write,
            ) from exc
        except httpx.TransportError as exc:
            self._record(method, path, None, None, started)
            raise ApiError(
                side=self.side,
                method=method,
                path=path,
                status=None,
                message=f"Could not reach {self.side}: {exc.__class__.__name__}.",
                unknown_outcome=is_write,
            ) from exc

        request_id = next(
            (response.headers[h] for h in _REQUEST_ID_HEADERS if h in response.headers), None
        )
        self._record(method, path, response.status_code, request_id, started)
        if response.status_code == 404 and allow_404:
            return None
        if response.status_code >= 400:
            raise ApiError(
                side=self.side,
                method=method,
                path=path,
                status=response.status_code,
                message=_error_message(response),
                unknown_outcome=is_write and response.status_code >= 500,
            )
        if not response.content:
            return None
        try:
            return response.json()
        except ValueError:
            return None

    def _record(
        self, method: str, path: str, code: int | None, request_id: str | None, started: float
    ) -> None:
        ms = int((time.monotonic() - started) * 1000)
        log.info("%s %s %s -> %s (%d ms)", self.side, method, path, code, ms)
        calls = current_calls.get()
        if calls is not None:
            calls.append(CallRecord(self.side, method, path, code, request_id, ms))


def items(body: Any, *keys: str) -> list[dict[str, Any]]:
    """Return the list of objects in a list response, whichever envelope the API uses."""
    if isinstance(body, list):
        return [x for x in body if isinstance(x, dict)]
    if isinstance(body, dict):
        for key in (*keys, "objects", "data", "results", "items"):
            value = body.get(key)
            if isinstance(value, list):
                return [x for x in value if isinstance(x, dict)]
    return []


def pick(obj: dict[str, Any] | None, *keys: str) -> Any:
    """First non-empty value among `keys`, for APIs whose field names vary between endpoints."""
    if not obj:
        return None
    for key in keys:
        value = obj.get(key)
        if value not in (None, ""):
            return value
    return None
