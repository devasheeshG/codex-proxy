"""Requests are held while API fallbacks are busy or rate limited."""

import uuid
from threading import Timer
from time import monotonic

import httpx
import pytest
import respx

from app.routes import proxy
from app.utils import account_limiter
from tests.test_fallbacks import _completed_sse, _create


def _upstream():
    return respx.post("https://fallback.example/v1/responses")


def _ok():
    return httpx.Response(200, content=_completed_sse("gpt-6-sol"), headers={"content-type": "text/event-stream"})


def _ask(client, key):
    return client.post("/api/v1/responses", headers={"Authorization": f"Bearer {key}"}, json={"model": "gpt-6-sol", "input": "hi"})


def _hold(monkeypatch, provider_id):
    """Fill the provider's only slot."""
    monkeypatch.setattr(proxy.settings, "FALLBACK_MAX_CONCURRENT_REQUESTS", 1)
    return account_limiter.try_acquire(uuid.UUID(provider_id), 1)


@pytest.fixture
def waiting(monkeypatch):
    monkeypatch.setattr(proxy.settings, "POOL_WAIT_TIMEOUT_SECONDS", 3)
    monkeypatch.setattr(proxy.settings, "POOL_WAIT_POLL_INTERVAL_SECONDS", 0.05)


@respx.mock
def test_a_busy_fallback_is_waited_for(client, admin_headers, make_user, monkeypatch, waiting):
    lease = _hold(monkeypatch, _create(client, admin_headers)["id"])
    route = _upstream().mock(return_value=_ok())
    key = make_user("busy", fallback_enabled=True)
    Timer(0.4, lease.release).start()

    response = _ask(client, key)

    assert response.status_code == 200, response.text
    assert route.call_count == 1


@respx.mock
def test_a_rate_limited_fallback_is_retried_after_its_cooldown(client, admin_headers, make_user, waiting):
    _create(client, admin_headers)
    route = _upstream().mock(side_effect=[httpx.Response(429, headers={"retry-after": "1"}, json={}), _ok()])
    key = make_user("limited", fallback_enabled=True)

    assert _ask(client, key).status_code == 200
    assert route.call_count == 2


@respx.mock
def test_a_cooldown_longer_than_the_wait_fails_at_once(client, admin_headers, make_user, waiting):
    _create(client, admin_headers)
    route = _upstream().mock(return_value=httpx.Response(429, headers={"retry-after": "600"}, json={}))
    key = make_user("long", fallback_enabled=True)
    started = monotonic()

    assert _ask(client, key).status_code == 503
    assert route.call_count == 1
    assert monotonic() - started < 2


@respx.mock
def test_a_refusal_is_not_waited_on(client, admin_headers, make_user, waiting):
    _create(client, admin_headers)
    route = _upstream().mock(return_value=httpx.Response(403, json={}))
    key = make_user("refused", fallback_enabled=True)
    started = monotonic()

    assert _ask(client, key).status_code == 503
    assert route.call_count == 1
    assert monotonic() - started < 2
