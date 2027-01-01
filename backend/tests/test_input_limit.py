"""A request whose billed input is over the user's limit is failed after the provider answers."""

import asyncio
import json

import httpx
import pytest
import respx

from app.routes import proxy
from tests.test_fallbacks import _completed_sse, _create

COMPACTION = {"x-codex-turn-metadata": json.dumps({"request_kind": "compaction"})}


def _upstream(input_tokens: int):
    delta = {"type": "response.output_text.delta", "output_index": 0, "content_index": 0, "delta": "secret answer"}
    content = f"event: {delta['type']}\ndata: {json.dumps(delta)}\n\n".encode() + _completed_sse("gpt-6-sol", input_tokens)
    return respx.post("https://fallback.example/v1/responses").mock(
        return_value=httpx.Response(200, content=content, headers={"content-type": "text/event-stream"})
    )


@pytest.fixture
def ask(client, admin_headers):
    _create(client, admin_headers)
    user = client.post("/api/v1/users", headers=admin_headers, json={"name": "limited", "max_input_tokens": 1000, "fallback_enabled": True})
    user_id = user.json()["user"]["id"]
    secret = client.post(f"/api/v1/users/{user_id}/keys", headers=admin_headers, json={"label": "k"}).json()["secret"]

    def _ask(path="/responses", **body):
        content = {"messages": [{"role": "user", "content": "hi"}]} if path == "/chat/completions" else {"input": "hi"}
        return client.post(f"/api/v1{path}", headers={"Authorization": f"Bearer {secret}"}, json={"model": "gpt-6-sol", **content, **body})

    return _ask


@respx.mock
@pytest.mark.parametrize("path", ["/responses", "/chat/completions"])
def test_a_non_streaming_request_over_the_limit_gets_a_400(ask, client, admin_headers, path):
    route = _upstream(1001)
    response = ask(path)
    assert route.call_count == 1
    assert response.status_code == 400, response.text
    assert response.json()["error"]["code"] == "context_length_exceeded"
    events = client.get("/api/v1/events", headers=admin_headers, params={"event_type": "request.rejected"}).json()["events"]
    assert events[0]["metadata"]["request_outcome"] == "failed"
    assert events[0]["metadata"]["input_tokens"] == 1001


@respx.mock
@pytest.mark.parametrize("path", ["/responses", "/chat/completions"])
def test_a_stream_over_the_limit_yields_the_failure_and_no_output(ask, path):
    _upstream(1001)
    response = ask(path, stream=True)
    assert "context_length_exceeded" in response.text
    assert "secret answer" not in response.text
    assert "response.completed" not in response.text
    assert '"finish_reason":"stop"' not in response.text


@respx.mock
@pytest.mark.parametrize("path", ["/responses", "/chat/completions"])
def test_a_held_stream_within_the_limit_is_released_whole(ask, path):
    _upstream(1000)
    response = ask(path, stream=True)
    assert "secret answer" in response.text
    assert "context_length_exceeded" not in response.text


@respx.mock
def test_codex_compaction_is_not_failed(ask):
    _upstream(5000)
    response = ask(stream=True, client_metadata=COMPACTION)
    assert "secret answer" in response.text
    assert "response.completed" in response.text


def test_a_held_stream_sends_heartbeats_while_output_is_still_arriving(monkeypatch):
    monkeypatch.setattr(proxy, "_SSE_KEEPALIVE_SECONDS", 0.0)

    async def frames():
        yield b"event: a\n\n"
        yield b": proxy keepalive\n\n"
        yield b"event: b\n\n"

    async def collect():
        return [frame async for frame in proxy._hold_until_counted(frames(), b"beat")]

    assert asyncio.run(collect()) == [b"beat", b"beat", b"beat", b"event: a\n\n", b"event: b\n\n"]
