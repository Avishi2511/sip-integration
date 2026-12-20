import httpx
import pytest

from sip_connect.adapters.http import ApiClient, ApiError, CallRecord, current_calls, items, pick


def _client(handler) -> ApiClient:  # type: ignore[no-untyped-def]
    return ApiClient(
        side="partner",
        base_url="https://p.test",
        headers={"Authorization": "Bearer secret"},
        timeout=1,
        transport=httpx.MockTransport(handler),
    )


async def test_records_calls_without_secrets() -> None:
    client = _client(lambda r: httpx.Response(200, json={"ok": 1}, headers={"x-request-id": "r1"}))
    calls: list[CallRecord] = []
    token = current_calls.set(calls)
    try:
        assert await client.request("POST", "/thing", json={"password": "p"}) == {"ok": 1}
    finally:
        current_calls.reset(token)
    assert len(calls) == 1
    record = calls[0].as_dict()
    assert record["code"] == 200 and record["request_id"] == "r1" and record["path"] == "/thing"
    assert "secret" not in str(record) and "password" not in str(record)


async def test_4xx_raises_with_partner_message() -> None:
    client = _client(lambda r: httpx.Response(400, json={"message": "bad number"}))
    with pytest.raises(ApiError) as info:
        await client.request("POST", "/x")
    assert info.value.status == 400 and info.value.message == "bad number"
    assert not info.value.unknown_outcome


@pytest.mark.parametrize("method,unknown", [("POST", True), ("GET", False)])
async def test_5xx_is_unknown_outcome_only_for_writes(method: str, unknown: bool) -> None:
    client = _client(lambda r: httpx.Response(503, text="down"))
    with pytest.raises(ApiError) as info:
        await client.request(method, "/x")
    assert info.value.unknown_outcome is unknown


async def test_timeout_is_unknown_outcome() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        raise httpx.ReadTimeout("slow", request=request)

    with pytest.raises(ApiError) as info:
        await _client(handler).request("POST", "/x")
    assert info.value.unknown_outcome and info.value.status is None


async def test_allow_404_returns_none() -> None:
    client = _client(lambda r: httpx.Response(404))
    assert await client.request("DELETE", "/x", allow_404=True) is None


def test_items_and_pick() -> None:
    assert items({"objects": [{"a": 1}, "junk"]}) == [{"a": 1}]
    assert items([{"a": 1}]) == [{"a": 1}]
    assert items(None) == []
    assert pick({"a": "", "b": 2}, "a", "b") == 2
