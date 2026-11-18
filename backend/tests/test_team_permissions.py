"""Dashboard team-member authentication and permission boundaries."""

import uuid


def _login(client, username: str, password: str) -> dict[str, str]:
    response = client.post("/api/v1/auth/login", json={"username": username, "password": password})
    assert response.status_code == 200, response.text
    return {"Authorization": f"Bearer {response.json()['token']}"}


def test_overview_member_gets_analytics_without_management_access(client, admin_headers):
    password = "member-password-123"
    created = client.post(
        "/api/v1/team/members",
        headers=admin_headers,
        json={
            "username": "viewer",
            "password": password,
            "permissions": ["analytics:read"],
        },
    )
    assert created.status_code == 201, created.text

    headers = _login(client, "viewer", password)
    profile = client.get("/api/v1/auth/me", headers=headers)
    assert profile.status_code == 200
    assert profile.json()["permissions"] == ["analytics:read"]
    assert client.get("/api/v1/lookups/users", headers=headers).status_code == 200
    assert client.get("/api/v1/lookups", headers=headers).status_code == 200
    assert client.get("/api/v1/stats/dashboard", headers=headers).status_code == 200
    assert client.get("/api/v1/accounts", headers=headers).status_code == 403
    assert client.get("/api/v1/users", headers=headers).status_code == 403
    assert client.get("/api/v1/team/members", headers=headers).status_code == 403
    assert client.get(f"/api/v1/requests/{uuid.uuid4()}", headers=headers).status_code == 403


def test_disabling_member_invalidates_existing_session(client, admin_headers):
    password = "member-password-123"
    created = client.post(
        "/api/v1/team/members",
        headers=admin_headers,
        json={
            "username": "operator",
            "password": password,
            "permissions": ["accounts:read", "accounts:write", "analytics:read"],
        },
    )
    member_id = created.json()["member"]["id"]
    headers = _login(client, "operator", password)
    disabled = client.put(
        f"/api/v1/team/members/{member_id}",
        headers=admin_headers,
        json={"active": False},
    )
    assert disabled.status_code == 200
    assert client.get("/api/v1/auth/me", headers=headers).status_code == 401


def test_legacy_archive_permission_is_returned_under_canonical_name(client, admin_headers):
    created = client.post(
        "/api/v1/team/members",
        headers=admin_headers,
        json={
            "username": "archive-viewer",
            "password": "member-password-123",
            "permissions": ["events:archive:read"],
        },
    )
    assert created.status_code == 201, created.text
    assert created.json()["member"]["permissions"] == ["analytics:events:archive:read"]

    headers = _login(client, "archive-viewer", "member-password-123")
    assert client.get("/api/v1/auth/me", headers=headers).json()["permissions"] == ["analytics:events:archive:read"]


def _reauth_member(client, admin_headers, permissions, username="reauth-operator"):
    response = client.post(
        "/api/v1/team/members",
        headers=admin_headers,
        json={
            "username": username,
            "password": "member-password-123",
            "permissions": permissions,
        },
    )
    assert response.status_code == 201, response.text
    return _login(client, username, "member-password-123")


def test_reauth_permission_blocks_all_other_account_mutations(client, admin_headers, seed_account):
    account_id = seed_account("reauth-boundary")
    headers = _reauth_member(client, admin_headers, ["accounts:read", "accounts:reauth"])
    assert client.get("/api/v1/accounts", headers=headers).status_code == 200
    for method, path, payload in [
        ("POST", "/accounts/oauth/start", {}),
        ("POST", "/accounts/oauth/complete", {}),
        ("PUT", f"/accounts/{account_id}", {"label": "changed", "auto_limit_reset_enabled": True}),
        ("PUT", "/accounts/priorities", {"account_ids": [str(account_id)]}),
        ("PUT", "/accounts/priorities/bulk", {}),
        ("POST", f"/accounts/{account_id}/enable", {}),
        ("POST", f"/accounts/{account_id}/disable", {}),
        ("POST", f"/accounts/{account_id}/refresh-quota", {}),
        ("POST", f"/accounts/{account_id}/warmup", {}),
        ("POST", f"/accounts/{account_id}/limit-resets/consume", {}),
        ("DELETE", f"/accounts/{account_id}", None),
    ]:
        response = client.request(method, "/api/v1" + path, headers=headers, json=payload)
        assert response.status_code == 403, (method, path, response.status_code, response.text)
    for permission in ["accounts:read", "accounts:write"]:
        other = _reauth_member(client, admin_headers, [permission], username=permission.replace(":", "-"))
        assert client.post(f"/api/v1/accounts/{account_id}/oauth/start", headers=other).status_code == 403
        assert client.post(f"/api/v1/accounts/{account_id}/oauth/complete", headers=other, json={}).status_code == 403
    assert client.post(f"/api/v1/accounts/{uuid.uuid4()}/oauth/start", headers=headers).status_code == 404
    catalog = client.get("/api/v1/team/permissions", headers=admin_headers)
    assert "accounts:reauth" in catalog.text


def test_reauth_only_can_reconnect_and_cannot_enable_disabled_account(client, admin_headers, seed_account, monkeypatch):
    from datetime import datetime, timedelta, timezone

    from app.routes import accounts as routes
    from app.utils import crypto
    from app.utils.models.api import AccountStatus
    from app.utils.postgres import AccountDb
    from app.utils.postgres.base import SessionFactory

    account_id = seed_account("reauth-success", status=AccountStatus.DISABLED)
    tokens = {
        "access_token": "new-access",
        "refresh_token": "new-refresh",
        "expires_at": datetime.now(timezone.utc) + timedelta(hours=2),
        "account_id": "chatgpt-reauth-success",
        "tier": "plus",
    }
    monkeypatch.setattr(
        routes.oauth,
        "request_device_code",
        lambda: {"verification_url": "https://example.com", "user_code": "code", "device_auth_id": "device", "interval": 5},
    )
    monkeypatch.setattr(routes, "_flow_token", lambda device: "test-flow")
    monkeypatch.setattr(routes, "_tokens_from_flow", lambda *args, **kwargs: tokens)
    monkeypatch.setattr(routes, "_probe_account", lambda *args, **kwargs: False)
    headers = _reauth_member(client, admin_headers, ["accounts:read", "accounts:reauth"])
    response = client.post(f"/api/v1/accounts/{account_id}/oauth/start", headers=headers)
    assert response.status_code == 200, response.text
    response = client.post(f"/api/v1/accounts/{account_id}/oauth/complete", headers=headers, json={"flow_token": "test-flow"})
    assert response.status_code == 200, response.text
    assert response.json()["account"]["status"] == "DISABLED"
    with SessionFactory() as db:
        account = db.get(AccountDb, account_id)
        assert crypto.decrypt(account.access_token_enc) == "new-access"
        assert account.label == "reauth-success"
        assert db.query(AccountDb).count() == 1
    # Owners retain the same explicit reauth endpoints.
    assert client.post(f"/api/v1/accounts/{account_id}/oauth/start", headers=admin_headers).status_code == 200
