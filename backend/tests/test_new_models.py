"""Model rollout regressions: discovery, policy, routing, and accounting."""

import json

import httpx
import pytest
import respx

from app import config, pricing
from app.model_catalog import DEFAULT_MODEL_IDS
from app.utils.postgres import AccountDb
from app.utils.postgres.base import SessionFactory

NEW_MODELS = ("gpt-6.3-astra", "gpt-6.2-astra", "gpt-6.2-sol", "gpt-6.1-terra")
RESPONSES = f"{config.UPSTREAM_CODEX_BASE_URL}/responses"


@pytest.mark.parametrize("model", NEW_MODELS)
@respx.mock
def test_new_model_routes_with_stale_catalog_and_respects_user_policy(client, admin_headers, seed_account, model):
    account_id = seed_account("stale-catalog")
    with SessionFactory() as db:
        db.get(AccountDb, account_id).model_catalog_json = '[{"slug":"gpt-6-sol"}]'
        db.commit()
    created = client.post("/api/v1/users", headers=admin_headers, json={"name": "new-model", "allowed_models": [model]})
    assert created.status_code == 201, created.text
    user_id = created.json()["user"]["id"]
    key = client.post(f"/api/v1/users/{user_id}/keys", headers=admin_headers, json={"label": "test"}).json()["secret"]
    headers = {"Authorization": f"Bearer {key}"}
    assert model in client.get("/api/v1/users/model-options", headers=admin_headers).json()["models"]
    assert [m["id"] for m in client.get("/api/v1/models", headers=headers).json()["data"]] == [model]
    respx.route(host="testserver").pass_through()
    route = respx.post(RESPONSES).mock(return_value=httpx.Response(200, json={"model": model, "usage": {"input_tokens": 1, "output_tokens": 1}}))
    response = client.post("/api/v1/responses", headers=headers, json={"model": model, "input": "OK"})
    assert response.status_code == 200, response.text
    sent = json.loads(route.calls[0].request.content)
    assert sent["model"] == model
    assert sent["reasoning"]["effort"] == ("medium" if model in {"gpt-6.3-astra", "gpt-6.2-astra", "gpt-6.2-sol"} else "none")
    assert client.post("/api/v1/responses", headers=headers, json={"model": "gpt-6-sol", "input": "OK"}).status_code == 403
    assert route.call_count == 1


@pytest.mark.parametrize("model", NEW_MODELS)
@respx.mock
def test_new_model_rejection_fails_over_without_remapping(client, seed_account, make_user, model):
    for label in ("first", "second"):
        account_id = seed_account(label)
        with SessionFactory() as db:
            db.get(AccountDb, account_id).model_catalog_json = '[{"slug":"gpt-6-sol"}]'
            db.commit()
    key = make_user("failover")
    respx.route(host="testserver").pass_through()
    route = respx.post(RESPONSES).mock(
        side_effect=[
            httpx.Response(403, json={"error": {"message": "model is not available for this account"}}),
            httpx.Response(200, json={"model": model, "usage": {"input_tokens": 1, "output_tokens": 1}}),
        ]
    )
    response = client.post(
        "/api/v1/responses", headers={"Authorization": f"Bearer {key}"}, json={"model": model, "input": "OK", "reasoning": {"effort": "high"}}
    )
    assert response.status_code == 200, response.text
    assert [call.request.headers["chatgpt-account-id"] for call in route.calls] == ["chatgpt-first", "chatgpt-second"]
    assert all(json.loads(call.request.content)["reasoning"]["effort"] == "high" for call in route.calls)
    assert all(json.loads(call.request.content)["model"] == model for call in route.calls)


@pytest.mark.parametrize(("model", "expected"), [("gpt-6.3-astra", 97.6), ("gpt-6.2-astra", 97.6), ("gpt-6.2-sol", 24.4), ("gpt-6.1-terra", 12.2)])
def test_new_model_usage_prices_include_cache(model, expected):
    assert model in DEFAULT_MODEL_IDS
    assert pricing.cost_usd(
        model, input_tokens=4_000_000, output_tokens=1_000_000, cached_input_tokens=2_000_000, cache_write_tokens=1_000_000
    ) == pytest.approx(expected)
