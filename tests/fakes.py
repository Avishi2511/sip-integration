"""Stateful in-memory fakes of the Vobiz, Vapi and Retell APIs, served through httpx.MockTransport.

Failure injection: `fail[(METHOD, path_suffix)] = status` returns that status once;
`lose[(METHOD, path_suffix)] = True` applies the write, then times out (unknown outcome).
"""

from __future__ import annotations

import itertools
import json
import re
from typing import Any

import httpx

VOBIZ_AUTH_ID = "MA_TEST"
VOBIZ_TOKEN = "vobiz-token"
VAPI_KEY = "vapi-key"
RETELL_KEY = "retell-key"
NUMBER_RAW = "918012345678"
NUMBER = "+918012345678"


class _Fake:
    def __init__(self) -> None:
        self.fail: dict[tuple[str, str], int] = {}
        self.lose: dict[tuple[str, str], bool] = {}
        self.requests: list[tuple[str, str, Any]] = []
        self._ids = itertools.count(1)

    def new_id(self, prefix: str) -> str:
        return f"{prefix}{next(self._ids)}"

    def transport(self) -> httpx.MockTransport:
        return httpx.MockTransport(self._handle)

    def _handle(self, request: httpx.Request) -> httpx.Response:
        body = json.loads(request.content) if request.content else None
        path = self.local_path(request)
        method = request.method
        self.requests.append((method, path, body))
        key = (method, path)
        if not self.authorized(request):
            return httpx.Response(401, json={"message": "unauthorized"})
        if key in self.fail:
            return httpx.Response(self.fail.pop(key), json={"message": "injected failure"})
        response = self.route(method, path, body)
        if self.lose.pop(key, False):
            raise httpx.ReadTimeout("injected lost response", request=request)
        return response

    def local_path(self, request: httpx.Request) -> str:
        return request.url.path

    def authorized(self, request: httpx.Request) -> bool:
        raise NotImplementedError

    def route(self, method: str, path: str, body: Any) -> httpx.Response:
        raise NotImplementedError

    def writes(self) -> list[tuple[str, str]]:
        return [(m, p) for m, p, _ in self.requests if m != "GET"]


def _not_found() -> httpx.Response:
    return httpx.Response(404, json={"message": "not found"})


class FakeVobiz(_Fake):
    def __init__(self) -> None:
        super().__init__()
        self.credentials: dict[str, dict[str, Any]] = {}
        self.trunks: dict[str, dict[str, Any]] = {}
        self.uris: dict[str, dict[str, Any]] = {}
        self.numbers: dict[str, dict[str, Any]] = {
            NUMBER_RAW: {"number": NUMBER_RAW, "trunk_group_id": None, "application_id": None},
            "918099999999": {
                "number": "918099999999",
                "trunk_group_id": "other-trunk",
                "application_id": None,
            },
        }
        self.balance = 50.0
        self.cdrs: list[dict[str, Any]] = []
        self.active_calls_on: set[str] = set()
        # PRD risk: trunk create may not attach credential_uuid / primary_uri_uuid.
        self.ignore_trunk_attach = False

    def local_path(self, request: httpx.Request) -> str:
        return request.url.path.removeprefix(f"/api/v1/Account/{VOBIZ_AUTH_ID}")

    def authorized(self, request: httpx.Request) -> bool:
        return request.headers.get("X-Auth-Token") == VOBIZ_TOKEN

    def route(self, method: str, path: str, body: Any) -> httpx.Response:
        if (method, path) == ("GET", "/balance"):
            return httpx.Response(
                200,
                json={
                    "balances": [
                        {
                            "currency": "INR",
                            "balance": self.balance,
                            "available_balance": self.balance,
                        }
                    ]
                },
            )
        if (method, path) == ("GET", "/numbers"):
            # Shaped like the live API: the number is in `e164`.
            listed = [{**n, "e164": "+" + raw} for raw, n in self.numbers.items()]
            for n in listed:
                n.pop("number", None)
            return httpx.Response(200, json={"items": listed, "page": 1, "total": len(listed)})
        if m := re.fullmatch(r"/numbers/(?:\+|%2B)?(\d+)/(assign|unassign)", path):
            num = self.numbers.get(m[1])
            if num is None:
                return _not_found()
            num["trunk_group_id"] = body["trunk_group_id"] if m[2] == "assign" else None
            num["application_id"] = None
            return httpx.Response(200, json={"message": "ok"})
        if (method, path) == ("GET", "/cdr/recent"):
            return httpx.Response(200, json={"objects": self.cdrs})
        for collection, store, prefix, id_key in (
            ("credentials", self.credentials, "cred-", "credential_uuid"),
            ("trunks", self.trunks, "", "trunk_id"),
            ("origination-uris", self.uris, "uri-", "uri_uuid"),
        ):
            if path == f"/{collection}":
                if method == "GET":
                    return httpx.Response(200, json={"objects": list(store.values())})
                if collection == "credentials" and any(
                    c["username"] == body["username"] for c in store.values()
                ):
                    return httpx.Response(409, json={"message": "username exists"})
                obj_id = self.new_id(prefix or "tr")
                obj = {id_key: obj_id, **body}
                if collection == "credentials":
                    obj["password"] = "*****"  # Vobiz returns it redacted
                if collection == "origination-uris":
                    obj["transport"] = "udp"  # create can't set it; Vobiz infers one
                if collection == "trunks":
                    obj["trunk_domain"] = f"{obj_id}.sip.vobiz.ai"
                    if self.ignore_trunk_attach:
                        obj.pop("credential_uuid", None)
                        obj.pop("primary_uri_uuid", None)
                store[obj_id] = obj
                return httpx.Response(201, json=obj)
            if m := re.fullmatch(rf"/{collection}/([\w-]+)", path):
                obj = store.get(m[1])
                if obj is None:
                    return _not_found()
                if method == "GET":
                    return httpx.Response(200, json=obj)
                if method == "DELETE":
                    if collection == "trunks" and m[1] in self.active_calls_on:
                        self.active_calls_on.discard(m[1])  # calls end after one refusal
                        return httpx.Response(409, json={"message": "active calls"})
                    del store[m[1]]
                    return httpx.Response(204)
                obj.update(body)
                return httpx.Response(200, json=obj)
        return _not_found()


class FakeVapi(_Fake):
    def __init__(self) -> None:
        super().__init__()
        self.assistants = [{"id": "asst-1", "name": "Front desk"}]
        self.credentials: dict[str, dict[str, Any]] = {}
        self.numbers: dict[str, dict[str, Any]] = {}
        self.calls: list[dict[str, Any]] = []

    def authorized(self, request: httpx.Request) -> bool:
        return request.headers.get("Authorization") == f"Bearer {VAPI_KEY}"

    def route(self, method: str, path: str, body: Any) -> httpx.Response:
        if (method, path) == ("GET", "/assistant"):
            return httpx.Response(200, json=self.assistants)
        if (method, path) == ("POST", "/call/phone"):
            self.calls.append(body)
            return httpx.Response(201, json={"id": "call-1", "status": "queued"})
        for collection, store in (("credential", self.credentials), ("phone-number", self.numbers)):
            if path == f"/{collection}":
                if method == "GET":
                    return httpx.Response(200, json=list(store.values()))
                obj = {"id": self.new_id(collection[:4] + "-"), **body}
                if collection == "credential":
                    obj["outboundAuthenticationPlan"] = {
                        "authUsername": body.get("outboundAuthenticationPlan", {}).get(
                            "authUsername"
                        )
                    }
                store[obj["id"]] = obj
                return httpx.Response(201, json=obj)
            if m := re.fullmatch(rf"/{collection}/([\w-]+)", path):
                obj = store.get(m[1])
                if obj is None:
                    return _not_found()
                if method == "GET":
                    return httpx.Response(200, json=obj)
                if method == "DELETE":
                    del store[m[1]]
                    return httpx.Response(200, json=obj)
                obj.update(body)
                if "outboundAuthenticationPlan" in body:
                    obj["outboundAuthenticationPlan"] = {
                        "authUsername": body["outboundAuthenticationPlan"]["authUsername"]
                    }
                return httpx.Response(200, json=obj)
        return _not_found()


class FakeRetell(_Fake):
    def __init__(self) -> None:
        super().__init__()
        self.agents = [
            {"agent_id": "agent-1", "agent_name": "Sales", "version": 1},
            {"agent_id": "agent-1", "agent_name": "Sales", "version": 2},
        ]
        self.numbers: dict[str, dict[str, Any]] = {}
        self.calls: list[dict[str, Any]] = []

    def authorized(self, request: httpx.Request) -> bool:
        return request.headers.get("Authorization") == f"Bearer {RETELL_KEY}"

    def route(self, method: str, path: str, body: Any) -> httpx.Response:
        if (method, path) == ("GET", "/list-agents"):
            return httpx.Response(200, json=self.agents)
        if (method, path) == ("POST", "/import-phone-number"):
            if body["phone_number"] in self.numbers:
                return httpx.Response(400, json={"message": "number already exists"})
            stored = {k: v for k, v in body.items() if k != "sip_trunk_auth_password"}
            self.numbers[body["phone_number"]] = stored
            return httpx.Response(201, json=stored)
        if (method, path) == ("POST", "/v2/create-phone-call"):
            self.calls.append(body)
            return httpx.Response(201, json={"call_id": "rc-1", "call_status": "registered"})
        if m := re.fullmatch(r"/(get|update|delete)-phone-number/(\+\d+)", path):
            obj = self.numbers.get(m[2])
            if obj is None:
                return _not_found()
            if m[1] == "get":
                return httpx.Response(200, json=obj)
            if m[1] == "delete":
                del self.numbers[m[2]]
                return httpx.Response(204)
            obj.update(body)
            return httpx.Response(200, json=obj)
        return _not_found()


ELEVENLABS_KEY = "xi-key"


class FakeElevenLabs(_Fake):
    def __init__(self) -> None:
        super().__init__()
        self.agents = [{"agent_id": "el-agent-1", "name": "Concierge"}]
        self.numbers: dict[str, dict[str, Any]] = {}
        self.calls: list[dict[str, Any]] = []
        self.hosts: list[str] = []

    def authorized(self, request: httpx.Request) -> bool:
        self.hosts.append(request.url.host)
        return request.headers.get("xi-api-key") == ELEVENLABS_KEY

    def route(self, method: str, path: str, body: Any) -> httpx.Response:
        if (method, path) == ("GET", "/v1/convai/agents"):
            return httpx.Response(200, json={"agents": self.agents, "has_more": False})
        if (method, path) == ("POST", "/v1/convai/sip-trunk/outbound-call"):
            self.calls.append(body)
            return httpx.Response(200, json={"success": True, "sip_call_id": "sip-1"})
        if path == "/v1/convai/phone-numbers":
            if method == "GET":
                return httpx.Response(200, json=list(self.numbers.values()))
            number_id = self.new_id("phnum_")
            obj = {"phone_number_id": number_id, **_strip_password(body)}
            if "outbound_trunk_config" in obj:
                obj["outbound_trunk"] = obj.pop("outbound_trunk_config")
            self.numbers[number_id] = obj
            return httpx.Response(200, json={"phone_number_id": number_id})
        if m := re.fullmatch(r"/v1/convai/phone-numbers/([\w-]+)", path):
            obj = self.numbers.get(m[1])
            if obj is None:
                return _not_found()
            if method == "GET":
                return httpx.Response(200, json=obj)
            if method == "DELETE":
                del self.numbers[m[1]]
                return httpx.Response(200, json={})
            patch = _strip_password(body)
            if "agent_id" in patch:
                obj["assigned_agent"] = {"agent_id": patch.pop("agent_id")}
            if "outbound_trunk_config" in patch:
                obj["outbound_trunk"] = patch.pop("outbound_trunk_config")
            obj.update(patch)
            return httpx.Response(200, json=obj)
        return _not_found()


def _strip_password(body: dict[str, Any]) -> dict[str, Any]:
    """ElevenLabs never returns the trunk password."""
    out = json.loads(json.dumps(body))
    creds = out.get("outbound_trunk_config", {}).get("credentials")
    if isinstance(creds, dict):
        creds.pop("password", None)
    return out
