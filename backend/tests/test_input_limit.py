"""Per-user input-token limits are enforced before anything is sent upstream."""

import base64
import struct

import pytest

from app.utils import input_limit


def _png(width: int, height: int) -> str:
    raw = b"\x89PNG\r\n\x1a\n" + b"\x00\x00\x00\rIHDR" + struct.pack(">II", width, height) + b"\x00" * 20_000
    return "data:image/png;base64," + base64.b64encode(raw).decode()


def test_inline_images_count_by_size_not_by_encoded_length():
    body = {"input": [{"role": "user", "content": [{"type": "input_image", "image_url": _png(640, 320)}]}]}
    assert 200 <= input_limit.estimate_tokens(body) < 250


def test_text_that_looks_like_an_image_is_still_counted_as_text():
    body = {"input": "data:image/png;base64," + "hello world " * 5_000}
    assert input_limit.estimate_tokens(body) > 9_000


def test_replayed_blobs_are_not_counted():
    blob = "A" * 200_000
    body = {"input": [{"type": "reasoning", "encrypted_content": blob, "summary": []}, {"type": "function_call", "encrypted_content": blob}]}
    assert input_limit.estimate_tokens(body) < 20


def test_compacted_history_is_counted():
    assert input_limit.estimate_tokens({"input": [{"type": "compaction", "encrypted_content": "A" * 200_000}]}) > 30_000


def _user_key(client, admin_headers, limit):
    user = client.post("/api/v1/users", headers=admin_headers, json={"name": "limited", "max_input_tokens": limit}).json()["user"]
    assert user["max_input_tokens"] == limit
    secret = client.post(f"/api/v1/users/{user['id']}/keys", headers=admin_headers, json={"label": "k"}).json()["secret"]
    return user, {"Authorization": f"Bearer {secret}"}


@pytest.mark.parametrize(
    ("path", "payload"),
    [
        ("/api/v1/responses", {"model": "gpt-6-sol", "input": "word " * 2_000}),
        ("/api/v1/responses/compact", {"model": "gpt-6-sol", "input": "word " * 2_000}),
        ("/api/v1/chat/completions", {"model": "gpt-6-sol", "messages": [{"role": "user", "content": "word " * 2_000}]}),
    ],
)
def test_oversized_requests_are_rejected(client, admin_headers, path, payload):
    _, headers = _user_key(client, admin_headers, 500)
    response = client.post(path, headers=headers, json=payload)
    assert response.status_code == 400, response.text
    assert response.json()["error"]["code"] == "context_length_exceeded"


def test_server_side_context_cannot_bypass_the_limit(client, admin_headers):
    _, headers = _user_key(client, admin_headers, 500)
    response = client.post("/api/v1/responses", headers=headers, json={"model": "gpt-6-sol", "input": "hi", "previous_response_id": "resp_1"})
    assert response.status_code == 400
    assert response.json()["error"]["param"] == "previous_response_id"
    unreadable = client.post("/api/v1/responses", headers=headers, content=b"\x1f\x8bnot json")
    assert unreadable.status_code == 400


def test_limit_is_cleared_with_zero_and_requests_within_it_pass(client, admin_headers):
    user, headers = _user_key(client, admin_headers, 100_000)
    payload = {"model": "gpt-6-sol", "input": "word " * 2_000}
    # No account is connected, so an admitted request ends in the pool's 503, not a 400.
    assert client.post("/api/v1/responses", headers=headers, json=payload).status_code != 400
    cleared = client.put(f"/api/v1/users/{user['id']}", headers=admin_headers, json={"max_input_tokens": 0})
    assert cleared.json()["user"]["max_input_tokens"] is None
