# Path: tests/test_fallbacks.py
# Description: CRUD, secret handling, spend caps, and routing tests for OpenAI-compatible fallbacks.

import asyncio
import json
from datetime import datetime, timezone
from threading import Timer
from time import monotonic

import httpx
import pytest
import respx

from app.routes import proxy
from app.utils import account_limiter, crypto, openai_fallbacks
from app.utils.postgres import OpenAIFallbackDb, UsageRecordDb
from app.utils.postgres.base import SessionFactory


def _create(client, admin_headers, **overrides):
    payload = {
        "label": "Reserve",
        "base_url": "https://fallback.example/v1/",
        "api_key": "sk-test-secret-value",
        "monthly_spend_limit_usd": 10.0,
        "priority": 2,
        **overrides,
    }
    response = client.post("/api/v1/fallbacks", headers=admin_headers, json=payload)
    assert response.status_code == 201, response.text
    return response.json()["fallback"]


def _completed_sse(model="gpt-6-luna", input_tokens=10, output_tokens=5):
    response = {
        "id": "resp_fallback",
        "object": "response",
        "created_at": int(datetime.now(timezone.utc).timestamp()),
        "status": "completed",
        "model": model,
        "output": [],
        "usage": {
            "input_tokens": input_tokens,
            "output_tokens": output_tokens,
            "total_tokens": input_tokens + output_tokens,
        },
    }
    return f"data: {json.dumps({'type': 'response.completed', 'response': response})}\n\n".encode()


def test_fallback_secret_is_write_only_and_lifecycle_is_managed(client, admin_headers):
    created = _create(client, admin_headers)
    rendered = json.dumps(created)
    assert "sk-test-secret-value" not in rendered
    assert created["key_hint"] == "••••alue"
    assert created["base_url"] == "https://fallback.example/v1"
    assert created["status"] == "ACTIVE"

    with SessionFactory() as db:
        stored = db.get(OpenAIFallbackDb, created["id"])
        assert stored.api_key_enc != "sk-test-secret-value"
        assert crypto.decrypt(stored.api_key_enc) == "sk-test-secret-value"

    disabled = client.post(
        f"/api/v1/fallbacks/{created['id']}/disable",
        headers=admin_headers,
    )
    assert disabled.status_code == 200
    assert disabled.json()["fallback"]["status"] == "DISABLED"

    enabled = client.post(
        f"/api/v1/fallbacks/{created['id']}/enable",
        headers=admin_headers,
    )
    assert enabled.status_code == 200
    assert enabled.json()["fallback"]["status"] == "ACTIVE"

    updated = client.put(
        f"/api/v1/fallbacks/{created['id']}",
        headers=admin_headers,
        json={"label": "Renamed", "clear_monthly_spend_limit": True, "priority": 1},
    )
    assert updated.status_code == 200
    assert updated.json()["fallback"]["label"] == "Renamed"
    assert updated.json()["fallback"]["monthly_spend_limit_usd"] is None
    with SessionFactory() as db:
        stored = db.get(OpenAIFallbackDb, created["id"])
        assert openai_fallbacks.api_key(stored) == "sk-test-secret-value"


def test_duplicate_fallback_credential_and_base_url_is_rejected(client, admin_headers):
    _create(client, admin_headers)
    response = client.post(
        "/api/v1/fallbacks",
        headers=admin_headers,
        json={
            "label": "Duplicate",
            "base_url": "https://fallback.example/v1",
            "api_key": "sk-test-secret-value",
            "priority": 1,
        },
    )
    assert response.status_code == 409


@respx.mock
def test_proxy_uses_fallback_only_when_subscription_pool_cannot_serve(
    client,
    admin_headers,
    make_user,
):
    fallback = _create(client, admin_headers, monthly_spend_limit_usd=1.0)
    route = respx.post("https://fallback.example/v1/responses").mock(
        return_value=httpx.Response(
            200,
            content=_completed_sse(),
            headers={"content-type": "text/event-stream", "x-request-id": "fallback-request"},
        )
    )
    key = make_user("fallback-user", fallback_enabled=True)

    response = client.post(
        "/api/v1/responses",
        headers={"Authorization": f"Bearer {key}"},
        json={"model": "gpt-6-luna", "input": "Reply OK", "max_output_tokens": 8},
    )

    assert response.status_code == 200, response.text
    sent = json.loads(route.calls[0].request.content)
    assert sent["max_output_tokens"] == 8
    assert sent["input"] == "Reply OK"
    assert route.calls[0].request.headers["authorization"] == "Bearer sk-test-secret-value"
    with SessionFactory() as db:
        record = db.query(UsageRecordDb).one()
        assert str(record.fallback_provider_id) == fallback["id"]
        assert record.account_id is None
        assert record.billed_cost_usd > 0


@pytest.mark.parametrize(
    ("slot_frees", "fallback_enabled", "model_blocked"),
    [(True, True, False), (False, True, False), (False, False, False), (False, True, True)],
)
@pytest.mark.respx(assert_all_called=False)
def test_stream_recovery_waits_for_pool_before_fallback(
    client, admin_headers, make_user, seed_account, monkeypatch, respx_mock, slot_frees, fallback_enabled, model_blocked
):
    _create(client, admin_headers)
    seed_account("stream-error")
    waiting_account = seed_account("busy-account")
    key = make_user("pool-wait-user", fallback_enabled=fallback_enabled)
    if model_blocked:
        from app.utils.postgres import UserDb

        with SessionFactory.begin() as db:
            db.query(UserDb).filter_by(name="pool-wait-user").one().fallback_model_policy_json = '{"denied_models":["gpt-6-sol"]}'
    fallback_allowed = fallback_enabled and not model_blocked
    monkeypatch.setattr(proxy, "_SSE_PREFETCH_SECONDS", 0.02)
    monkeypatch.setattr(proxy.settings, "POOL_WAIT_TIMEOUT_SECONDS", 1)
    monkeypatch.setattr(proxy.settings, "POOL_WAIT_POLL_INTERVAL_SECONDS", 0.04)
    monkeypatch.setattr(proxy.settings, "MAX_CONCURRENT_REQUESTS_PER_ACCOUNT", 1)
    monkeypatch.setattr(proxy.settings, "TRANSIENT_UPSTREAM_COOLDOWN_SECONDS", 5)
    lease = account_limiter.try_acquire(waiting_account, 1)
    release_slot = Timer(0.2, lease.release)
    error_at = None

    class ErrorStream(httpx.AsyncByteStream):
        async def __aiter__(self):
            nonlocal error_at
            yield b'data: {"type":"response.created","response":{"id":"resp_first"}}\n\n'
            await asyncio.sleep(0.08)
            if slot_frees:
                release_slot.start()
            error_at = monotonic()
            yield b'data: {"type":"error","error":{"code":"server_error","message":"Try again"}}\n\n'

    sse_headers = {"content-type": "text/event-stream"}
    pool = respx_mock.post("https://chatgpt.com/backend-api/codex/responses").mock(
        side_effect=[
            httpx.Response(200, headers=sse_headers, stream=ErrorStream()),
            httpx.Response(200, headers=sse_headers, content=_completed_sse()),
        ],
    )

    def fallback_response(_request):
        assert error_at is not None and monotonic() - error_at >= 1
        return httpx.Response(200, headers=sse_headers, content=_completed_sse())

    fallback = respx_mock.post("https://fallback.example/v1/responses").mock(side_effect=fallback_response)
    try:
        response = client.post(
            "/api/v1/responses",
            headers={"Authorization": f"Bearer {key}"},
            json={"model": "gpt-6-sol", "input": "Reply OK", "stream": True},
        )
    finally:
        if release_slot.ident is not None:
            release_slot.join()
        lease.release()

    assert response.status_code == 200, response.text
    assert ("response.completed" in response.text) == (slot_frees or fallback_allowed)
    assert ("capacity_exhausted" in response.text) == (not slot_frees and not fallback_allowed)
    assert ": proxy waiting for capacity" in response.text
    assert fallback.call_count == int(not slot_frees and fallback_allowed)
    assert pool.call_count == (2 if slot_frees else 1)
    with SessionFactory() as db:
        usage = db.query(UsageRecordDb).one()
        assert (usage.account_id == waiting_account) == slot_frees
        user_id = str(usage.user_id)

    activity = client.get("/api/v1/stats/activity", params={"user_id": user_id}, headers=admin_headers)
    assert activity.status_code == 200, activity.text
    points = activity.json()["points"]
    assert sum(point["pooled_failure_requests_by_user"].get(user_id, 0) for point in points) == int(not slot_frees)


@respx.mock
def test_user_model_override_is_applied_before_api_fallback(
    client,
    admin_headers,
):
    _create(client, admin_headers, monthly_spend_limit_usd=1.0)
    created = client.post(
        "/api/v1/users",
        headers=admin_headers,
        json={
            "name": "fallback-model-override-user",
            "fallback_enabled": True,
            "model_overrides": {"gpt-6-astra": "gpt-6-sol"},
        },
    )
    assert created.status_code == 201, created.text
    user_id = created.json()["user"]["id"]
    key_response = client.post(f"/api/v1/users/{user_id}/keys", headers=admin_headers, json={"label": "override-key"})
    assert key_response.status_code == 201, key_response.text

    route = respx.post("https://fallback.example/v1/responses").mock(
        return_value=httpx.Response(
            200,
            content=_completed_sse(model="gpt-6-sol"),
            headers={"content-type": "text/event-stream", "x-request-id": "fallback-override-request"},
        )
    )

    response = client.post(
        "/api/v1/responses",
        headers={"Authorization": f"Bearer {key_response.json()['secret']}"},
        json={"model": "gpt-6-astra", "input": "Reply OK", "max_output_tokens": 8},
    )

    assert response.status_code == 200, response.text
    assert json.loads(route.calls[0].request.content)["model"] == "gpt-6-sol"


@respx.mock
def test_exhausted_fallback_spend_cap_prevents_more_requests(
    client,
    admin_headers,
    make_user,
):
    fallback = _create(client, admin_headers, monthly_spend_limit_usd=0.0000001)
    route = respx.post("https://fallback.example/v1/responses").mock(
        return_value=httpx.Response(
            200,
            content=_completed_sse(),
            headers={"content-type": "text/event-stream"},
        )
    )
    key = make_user("capped-user", fallback_enabled=True)
    headers = {"Authorization": f"Bearer {key}"}
    payload = {"model": "gpt-6-luna", "input": "Reply OK"}

    first = client.post("/api/v1/responses", headers=headers, json=payload)
    second = client.post("/api/v1/responses", headers=headers, json=payload)

    assert first.status_code == 200
    assert second.status_code == 503
    assert route.call_count == 1
    listed = client.get("/api/v1/fallbacks", headers=admin_headers).json()["fallbacks"]
    item = next(value for value in listed if value["id"] == fallback["id"])
    assert item["monthly_spend_usd"] > item["monthly_spend_limit_usd"]
    assert item["monthly_spend_remaining_usd"] == 0


@respx.mock
def test_fallback_health_check_refreshes_models_without_exposing_key(client, admin_headers):
    fallback = _create(client, admin_headers)
    route = respx.get("https://fallback.example/v1/models").mock(
        return_value=httpx.Response(200, json={"object": "list", "data": [{"id": "gpt-test", "object": "model"}]})
    )

    response = client.post(
        f"/api/v1/fallbacks/{fallback['id']}/test",
        headers=admin_headers,
    )

    assert response.status_code == 200
    result = response.json()["fallback"]
    assert result["provider_health"] == "HEALTHY"
    assert result["model_count"] == 1
    assert "sk-test-secret-value" not in response.text
    assert route.calls[0].request.headers["authorization"] == "Bearer sk-test-secret-value"


@respx.mock
def test_fallback_canary_uses_preferred_model_and_valid_minimum(client, admin_headers, monkeypatch):
    from app.routes import fallbacks

    monkeypatch.setattr(fallbacks.settings, "FALLBACK_GENERATION_CANARY_ENABLED", True)
    monkeypatch.setattr(fallbacks.settings, "FALLBACK_CANARY_MAX_OUTPUT_TOKENS", 1)
    fallback = _create(client, admin_headers)
    respx.get("https://fallback.example/v1/models").mock(
        return_value=httpx.Response(
            200,
            json={"object": "list", "data": [{"id": "gpt-5-nano"}, {"id": "gpt-6.2-sol"}]},
        )
    )
    canary = respx.post("https://fallback.example/v1/responses").mock(return_value=httpx.Response(200, json={"model": "gpt-6.2-sol", "usage": {}}))

    response = client.post(f"/api/v1/fallbacks/{fallback['id']}/test", headers=admin_headers)

    assert response.status_code == 200, response.text
    assert response.json()["fallback"]["provider_health"] == "HEALTHY"
    body = json.loads(canary.calls[0].request.content)
    assert body["model"] == "gpt-6.2-sol"
    assert body["max_output_tokens"] == 16


@respx.mock
def test_long_context_fallback_pricing_reconciles_old_cost_and_enforces_cap(client, admin_headers, make_user):
    from app.scripts.reprice_fallback_usage import reprice

    fallback = _create(client, admin_headers, monthly_spend_limit_usd=1.0)
    route = respx.post("https://fallback.example/v1/responses").mock(
        return_value=httpx.Response(
            200,
            content=_completed_sse(model="gpt-6.2-sol", input_tokens=300_000, output_tokens=1_000),
            headers={"content-type": "text/event-stream"},
        )
    )
    headers = {"Authorization": f"Bearer {make_user('long-context', fallback_enabled=True)}"}
    payload = {"model": "gpt-6.2-sol", "input": "OK"}
    assert client.post("/api/v1/responses", headers=headers, json=payload).status_code == 200

    with SessionFactory.begin() as db:
        record = db.query(UsageRecordDb).one()
        assert record.billed_cost_usd == 1.215
        record.billed_cost_usd = 0.61

    with SessionFactory.begin() as db:
        assert reprice(db) == (1, 0.61, 1.215)
        assert db.query(UsageRecordDb).one().billed_cost_usd == 0.61
        assert reprice(db, apply=True) == (1, 0.61, 1.215)
        assert reprice(db, apply=True)[0] == 0

    overview = client.get("/api/v1/stats/overview", headers=admin_headers).json()
    assert overview["api_equivalent_cost_usd"] == round(1.215, 2)
    providers = client.get("/api/v1/fallbacks", headers=admin_headers).json()["fallbacks"]
    assert next(item for item in providers if item["id"] == fallback["id"])["monthly_spend_usd"] == 1.215
    assert client.post("/api/v1/responses", headers=headers, json=payload).status_code == 503
    assert route.call_count == 1


@pytest.mark.parametrize("block", ["neither", "provider", "user", "empty"])
@pytest.mark.respx(assert_all_called=False)
def test_fallback_model_policy_uses_effective_model(client, admin_headers, respx_mock, block):
    effective, requested = "gpt-6-sol", "gpt-6-luna"
    provider_policy = (
        {"allowed_models": None, "denied_models": [effective]}
        if block == "provider"
        else {
            "allowed_models": [effective],
            "denied_models": [],
        }
    )
    provider = _create(client, admin_headers, fallback_model_policy={"allowed_models": []})
    updated = client.put(f"/api/v1/fallbacks/{provider['id']}", headers=admin_headers, json={"fallback_model_policy": provider_policy})
    assert updated.status_code == 200, updated.text
    assert updated.json()["fallback"]["fallback_model_policy"] == provider_policy
    user_policy = {
        "allowed_models": None if block == "user" else ([] if block == "empty" else [effective.upper(), effective]),
        "denied_models": [effective] if block == "user" else [],
    }
    created = client.post(
        "/api/v1/users",
        headers=admin_headers,
        json={
            "name": "restricted-fallback",
            "fallback_enabled": True,
            "fallback_model_policy": user_policy,
            "model_overrides": {requested: effective},
        },
    )
    assert created.status_code == 201, created.text
    user = created.json()["user"]
    assert user["fallback_model_policy"]["allowed_models"] == (None if block == "user" else ([] if block == "empty" else [effective]))
    issued = client.post(f"/api/v1/users/{user['id']}/keys", headers=admin_headers, json={"label": "routing"})
    headers = {"Authorization": "Bearer " + issued.json()["secret"]}
    route = respx_mock.post("https://fallback.example/v1/responses").mock(
        return_value=httpx.Response(200, content=_completed_sse(), headers={"content-type": "text/event-stream"})
    )
    response = client.post("/api/v1/responses", headers=headers, json={"model": requested, "input": "OK"})
    if block == "neither":
        assert response.status_code == 200, response.text
        assert json.loads(route.calls[0].request.content)["model"] == effective
    else:
        assert response.status_code == 503, response.text
        assert route.call_count == 0


@pytest.mark.parametrize(
    "policy",
    [
        {"allowed_models": ["invented-model"]},
        {"denied_models": ["invented-model"]},
        {"allowed_models": ["gpt-6-sol"], "denied_models": ["gpt-6-luna"]},
    ],
)
def test_policy_changes_reject_unknown_models_or_mixed_modes(client, admin_headers, policy):
    provider = _create(client, admin_headers)
    user = client.post("/api/v1/users", headers=admin_headers, json={"name": "policy-user"}).json()["user"]
    for path in (f"/api/v1/fallbacks/{provider['id']}", f"/api/v1/users/{user['id']}"):
        response = client.put(path, headers=admin_headers, json={"fallback_model_policy": policy})
        assert response.status_code == 422, response.text
    for path, body in (
        ("/api/v1/fallbacks", {"label": "API", "base_url": "https://other.example", "api_key": "test-api-secret"}),
        ("/api/v1/users", {"name": "another"}),
        ("/api/v1/presets", {"name": "Policy preset"}),
    ):
        response = client.post(path, headers=admin_headers, json={**body, "fallback_model_policy": policy})
        assert response.status_code == 422, response.text


def test_provider_model_options_cover_configured_and_discovered_models(client, admin_headers):
    provider = _create(client, admin_headers)
    provider_id = provider["id"]
    with SessionFactory.begin() as db:
        db.get(OpenAIFallbackDb, provider_id).model_catalog_json = '[{"id":"discovered-model"}]'
    response = client.get("/api/v1/fallbacks", headers=admin_headers).json()
    assert "gpt-6-sol" in response["configured_models"]
    assert response["fallbacks"][0]["discovered_models"] == ["discovered-model"]
    path = f"/api/v1/fallbacks/{provider_id}"
    saved = client.put(
        path,
        headers=admin_headers,
        json={
            "base_url": provider["base_url"],
            "fallback_model_policy": {"allowed_models": ["discovered-model"]},
        },
    )
    assert saved.status_code == 200, saved.text
    assert saved.json()["fallback"]["discovered_models"] == ["discovered-model"]
    assert saved.json()["fallback"]["fallback_model_policy"]["allowed_models"] == ["discovered-model"]


def test_legacy_combined_rules_keep_effective_allowlist(client, admin_headers):
    provider = _create(client, admin_headers)
    with SessionFactory.begin() as db:
        db.get(OpenAIFallbackDb, provider["id"]).fallback_model_policy_json = json.dumps(
            {
                "allowed_models": ["legacy-model", "gpt-6-sol"],
                "denied_models": ["gpt-6-sol"],
            }
        )
    item = client.get("/api/v1/fallbacks", headers=admin_headers).json()["fallbacks"][0]
    assert item["fallback_model_policy"] == {"allowed_models": ["legacy-model"], "denied_models": []}
    response = client.put(
        f"/api/v1/fallbacks/{provider['id']}",
        headers=admin_headers,
        json={
            "fallback_model_policy": item["fallback_model_policy"],
        },
    )
    assert response.status_code == 200, response.text
