# Path: tests/test_provider_types.py
# Description: Provider types: addresses, model mapping, health checks, billing, failover and relay grants.

import ipaddress
import json

import httpx
import pytest
import respx
from sqlalchemy import text

from app.routes import fallbacks
from app.scripts import egress_relay, migrate
from app.utils import egress, provider_types
from app.utils.postgres import OpenAIFallbackDb, UsageRecordDb
from app.utils.postgres.base import SessionFactory, engine
from tests.test_fallbacks import _completed_sse

BEDROCK = "https://bedrock-runtime.us-east-1.amazonaws.com/openai/v1"
AZURE = "https://acme.openai.azure.com/openai/v1"
SSE = {"content-type": "text/event-stream"}
ASTRA_MAP = {"gpt-6.3-astra": "global.openai.gpt-6.3-astra"}
SOL_ONLY = {"allowed_models": ["gpt-6.2-sol"]}


def _bedrock_reply():
    return httpx.Response(200, content=_completed_sse("global.openai.gpt-6.2-sol"), headers=SSE)


def _post(client, admin_headers, **payload):
    body = {"label": payload.get("provider_type", "p"), "api_key": "secret-key-value", **payload}
    return client.post("/api/v1/fallbacks", headers=admin_headers, json=body)


def _create(client, admin_headers, **payload):
    response = _post(client, admin_headers, **payload)
    assert response.status_code == 201, response.text
    return response.json()["fallback"]


def _bedrock(client, admin_headers, **extra):
    payload = {"provider_type": "bedrock", "region": "us-east-1", "model_map": {"gpt-6.2-sol": "global.openai.gpt-6.2-sol"}, **extra}
    return _create(client, admin_headers, **payload)


def _ask(client, key, **extra):
    return client.post("/api/v1/responses", headers={"Authorization": f"Bearer {key}"}, json={"model": "gpt-6.2-sol", "input": "hi", **extra})


@pytest.mark.parametrize(
    ("payload", "base_url"),
    [
        ({"provider_type": "openai"}, "https://api.openai.com/v1"),
        ({"provider_type": "openai", "base_url": "https://evil.example/v1"}, "https://api.openai.com/v1"),
        ({"provider_type": "openai_compatible", "base_url": "https://x.example/v1/"}, "https://x.example/v1"),
        ({"provider_type": "azure", "base_url": "acme", "model_map": {"gpt-6.2-sol": ""}}, AZURE),
        ({"provider_type": "azure", "base_url": "https://acme.openai.azure.com/openai/v1/responses", "model_map": {"gpt-6.2-sol": "d"}}, AZURE),
        ({"provider_type": "bedrock", "region": "us-east-1", "model_map": {"gpt-6.2-sol": "global.openai.gpt-6.2-sol"}}, BEDROCK),
    ],
)
def test_each_type_derives_its_own_address(client, admin_headers, payload, base_url):
    assert _create(client, admin_headers, **payload)["base_url"] == base_url


@pytest.mark.parametrize(
    "payload",
    [
        {"provider_type": "openai_compatible"},
        {"provider_type": "azure", "base_url": "https://evil.example", "model_map": {"gpt-6.2-sol": "d"}},
        {"provider_type": "azure", "base_url": "acme"},
        {"provider_type": "bedrock", "region": "us-east-1.evil.example/", "model_map": {"gpt-6.2-sol": "m"}},
        {"provider_type": "bedrock", "region": "us-east-1"},
        {"provider_type": "bedrock", "region": "us-east-1", "model_map": {"not-a-model": "m"}},
        {"provider_type": "bedrock", "region": "us-east-1", "model_map": {"gpt-6.2-sol": "has space"}},
    ],
)
def test_incomplete_or_unsafe_provider_settings_are_rejected(client, admin_headers, payload):
    assert _post(client, admin_headers, **payload).status_code == 422


@respx.mock
def test_mapped_provider_renames_strips_premium_tier_and_bills_client_model(client, admin_headers, make_user):
    created = _bedrock(client, admin_headers, monthly_spend_limit_usd=5)
    assert created["region"] == "us-east-1" and created["discovered_models"] == ["gpt-6.2-sol"]
    route = respx.post(f"{BEDROCK}/responses").mock(
        return_value=httpx.Response(200, content=_completed_sse("global.openai.gpt-6.2-sol"), headers=SSE)
    )
    key = make_user("bedrock-user", fallback_enabled=True)

    response = _ask(client, key, service_tier="priority")

    assert response.status_code == 200, response.text
    assert response.json()["model"] == "gpt-6.2-sol"
    sent = json.loads(route.calls[0].request.content)
    assert sent["model"] == "global.openai.gpt-6.2-sol"
    assert "service_tier" not in sent
    with SessionFactory() as db:
        record = db.query(UsageRecordDb).one()
        assert record.model == "gpt-6.2-sol"
        assert record.billed_cost_usd > 0


@respx.mock
def test_streamed_mapped_usage_is_billed_under_client_model(client, admin_headers, make_user):
    _bedrock(client, admin_headers)
    respx.post(f"{BEDROCK}/responses").mock(return_value=_bedrock_reply())
    key = make_user("bedrock-stream", fallback_enabled=True)

    response = _ask(client, key, stream=True)

    assert "global.openai" not in response.text
    with SessionFactory() as db:
        assert db.query(UsageRecordDb).one().model == "gpt-6.2-sol"


@respx.mock
def test_mapped_provider_is_skipped_for_models_it_does_not_list(client, admin_headers, make_user):
    _bedrock(client, admin_headers)
    key = make_user("unlisted", fallback_enabled=True)

    assert _ask(client, key, model="gpt-6-luna").status_code == 503
    assert not respx.calls


@respx.mock
def test_foreign_encrypted_reasoning_is_dropped_and_retried_once(client, admin_headers, make_user):
    _bedrock(client, admin_headers)
    rejection = {"error": {"message": "invalid encrypted reasoning", "code": "validation_error"}}
    route = respx.post(f"{BEDROCK}/responses").mock(
        side_effect=[httpx.Response(400, json=rejection), httpx.Response(200, content=_completed_sse("gpt-6.2-sol"), headers=SSE)]
    )
    key = make_user("foreign", fallback_enabled=True)
    history = [{"type": "reasoning", "summary": [], "encrypted_content": "abc"}, {"role": "user", "content": "hi"}]

    assert _ask(client, key, input=history).status_code == 200
    assert [item.get("type") for item in json.loads(route.calls[1].request.content)["input"]] == [None]


@respx.mock
@pytest.mark.parametrize(
    ("status", "body"),
    [
        (401, {"error": {"message": "User x is not authorized to perform: bedrock:InvokeModel with an explicit deny"}}),
        (400, {"error": {"message": "The provided model identifier is invalid."}}),
    ],
)
def test_denied_or_unknown_model_moves_on_without_condemning_the_key(client, admin_headers, make_user, status, body):
    first = _bedrock(client, admin_headers, priority=1)
    _create(client, admin_headers, provider_type="openai_compatible", base_url="https://next.example/v1", priority=2)
    respx.post(f"{BEDROCK}/responses").mock(return_value=httpx.Response(status, json=body))
    respx.post("https://next.example/v1/responses").mock(return_value=httpx.Response(200, content=_completed_sse("gpt-6.2-sol"), headers=SSE))
    key = make_user("denied", fallback_enabled=True)

    assert _ask(client, key).status_code == 200
    with SessionFactory() as db:
        stored = db.get(OpenAIFallbackDb, first["id"])
        assert stored.provider_health.value != "REAUTH_REQUIRED"
        assert stored.status.value == "ACTIVE"


@respx.mock
def test_mapped_health_check_generates_on_each_model_without_listing(client, admin_headers, monkeypatch):
    monkeypatch.setattr(fallbacks.settings, "FALLBACK_GENERATION_CANARY_ENABLED", True)
    provider = _bedrock(client, admin_headers, model_map={"gpt-6.2-sol": "global.openai.gpt-6.2-sol", "gpt-6.3-astra": "wrong"})
    route = respx.post(f"{BEDROCK}/responses").mock(side_effect=[httpx.Response(200, json={}), httpx.Response(400, text="invalid model")])

    tested = client.post(f"/api/v1/fallbacks/{provider['id']}/test", headers=admin_headers).json()["fallback"]

    assert [json.loads(call.request.content)["model"] for call in route.calls] == ["global.openai.gpt-6.2-sol", "wrong"]
    assert tested["status"] == "ACTIVE"
    assert tested["provider_health"] == "DEGRADED"
    assert "gpt-6.3-astra" in tested["provider_health_message"]


def test_changing_the_model_list_keeps_the_stored_key(client, admin_headers):
    provider = _bedrock(client, admin_headers)

    response = client.put(
        f"/api/v1/fallbacks/{provider['id']}", headers=admin_headers, json={"model_map": {"gpt-6.3-astra": "global.openai.gpt-6.3-astra"}}
    )

    assert response.status_code == 200, response.text
    assert response.json()["fallback"]["model_map"] == ASTRA_MAP
    assert response.json()["fallback"]["base_url"] == BEDROCK
    assert response.json()["fallback"]["key_hint"] == provider["key_hint"]


def test_existing_providers_are_typed_by_host(client, admin_headers):
    azure = _create(
        client, admin_headers, provider_type="openai_compatible", base_url=AZURE, fallback_model_policy={"allowed_models": ["gpt-6.2-sol"]}
    )
    first_party = _create(client, admin_headers, provider_type="openai_compatible", base_url="https://api.openai.com/v1")
    other = _create(client, admin_headers, provider_type="openai_compatible", base_url="https://other.example/v1")
    with engine.begin() as connection:
        connection.execute(text("ALTER TABLE openai_fallbacks DROP COLUMN provider_type, DROP COLUMN model_map_json"))

    migrate._sync_fallback_provider_types()
    migrate._sync_fallback_provider_types()

    rows = {row["id"]: row for row in client.get("/api/v1/fallbacks", headers=admin_headers).json()["fallbacks"]}
    assert rows[azure["id"]]["provider_type"] == "azure"
    assert rows[azure["id"]]["model_map"] == {"gpt-6.2-sol": "gpt-6.2-sol"}
    assert rows[first_party["id"]]["provider_type"] == "openai"
    assert rows[other["id"]]["provider_type"] == "openai_compatible"


@pytest.mark.anyio
@pytest.mark.parametrize(
    ("host", "grant", "resolved", "allowed"),
    [
        ("api.listed.example", "", "8.8.8.8", True),
        ("bedrock.example", "good", "8.8.8.8", True),
        ("bedrock.example", "bad", "8.8.8.8", False),
        ("bedrock.example", "", "8.8.8.8", False),
        ("internal.example", "good", "169.254.169.254", False),
        ("internal.example", "good", "10.0.0.5", False),
    ],
)
async def test_relay_accepts_granted_hosts_only_on_public_addresses(monkeypatch, host, grant, resolved, allowed):
    token = "t" * 32
    dialled = []

    class Writer:
        data = b""

        def get_extra_info(self, _name):
            return None

        def write(self, chunk):
            self.data += chunk

        async def drain(self):
            return None

        def close(self):
            return None

        async def wait_closed(self):
            return None

    async def public_lookup(_name):
        return resolved if ipaddress.ip_address(resolved).is_global else None

    async def open_connection(address, port, **_kwargs):
        dialled.append(address)
        raise OSError("stop here")

    monkeypatch.setattr(egress_relay, "_public_address", public_lookup)
    monkeypatch.setattr(egress_relay.asyncio, "open_connection", open_connection)
    value = egress.host_grant(token, host) if grant == "good" else grant
    header = f"X-Egress-Grant: {value}\r\n" if value else ""

    class Reader:
        async def readuntil(self, _separator):
            return f"CONNECT {host}:443 HTTP/1.1\r\nProxy-Authorization: ok\r\n{header}\r\n".encode()

    writer = Writer()
    await egress_relay._handle_proxy(egress_relay.RelayTarget("a", 1, "127.0.0.1"), "ok", ("api.listed.example",), Reader(), writer, token)

    assert bool(dialled) is allowed
    assert (b"403" in writer.data) is not allowed


@pytest.mark.anyio
@pytest.mark.parametrize(("address", "public"), [("8.8.8.8", True), ("127.0.0.1", False), ("10.1.2.3", False), ("169.254.169.254", False)])
async def test_relay_resolves_only_public_addresses(address, public):
    assert (await egress_relay._public_address(address) == address) is public


@pytest.mark.parametrize("items", ["hi", [{"type": "message", "role": "user", "content": [{"type": "input_text", "text": "hi"}]}]])
def test_instructions_become_a_cacheable_developer_message(items):
    body = json.dumps({"model": "m", "instructions": "long rules", "input": items}).encode()

    sent = json.loads(provider_types.adapt_body("azure", body, {}, inline_instructions=True)[0])

    assert "instructions" not in sent
    assert "instructions" not in json.loads(provider_types.adapt_body("openai", body, {}, inline_instructions=True)[0])
    assert [item["role"] for item in sent["input"]] == ["developer", "user"]
    assert sent["input"][0]["content"][0]["text"] == "long rules"
    third_party = provider_types.adapt_body("openai_compatible", body, {}, inline_instructions=True)[0]
    for untouched in (provider_types.adapt_body("azure", body, {})[0], third_party):
        assert json.loads(untouched)["instructions"] == "long rules"


def test_classify_and_region():
    assert provider_types.classify(BEDROCK) == "bedrock"
    assert provider_types.region_of(BEDROCK) == "us-east-1"
