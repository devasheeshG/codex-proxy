"""A request whose billed input is over the user's limit is failed after the provider answers."""

import json

import httpx
import pytest
import respx

from tests.test_fallbacks import _completed_sse, _create

COMPACTION = {"x-codex-turn-metadata": json.dumps({"request_kind": "compaction"})}


def _upstream(input_tokens: int):
    return respx.post("https://fallback.example/v1/responses").mock(
        return_value=httpx.Response(200, content=_completed_sse("gpt-6-sol", input_tokens), headers={"content-type": "text/event-stream"})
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
def test_a_stream_over_the_limit_ends_in_a_failure_instead_of_completing(ask, path):
    _upstream(1001)
    response = ask(path, stream=True)
    assert "context_length_exceeded" in response.text
    assert "response.completed" not in response.text
    assert '"finish_reason":"stop"' not in response.text


@respx.mock
@pytest.mark.parametrize("stream", [True, False])
def test_requests_within_the_limit_are_untouched(ask, stream):
    _upstream(1000)
    response = ask(stream=stream)
    assert response.status_code == 200
    assert "context_length_exceeded" not in response.text


@respx.mock
def test_codex_compaction_is_not_failed(ask):
    _upstream(5000)
    response = ask(stream=True, client_metadata=COMPACTION)
    assert "response.completed" in response.text
