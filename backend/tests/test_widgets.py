from datetime import datetime, timedelta, timezone

import jwt

from app.config import get_settings


def test_widget_credentials_are_read_only_and_snapshot_is_minimal(client, admin_headers, seed_account):
    seed_account("widget-account")
    assert client.post("/api/v1/widgets/token").status_code == 401
    result = client.post("/api/v1/widgets/token", headers=admin_headers)
    assert result.status_code == 200
    headers = {"Authorization": "Bearer " + result.json()["token"]}
    response = client.get("/api/v1/widgets/snapshot", headers=headers)
    assert response.status_code == 200
    data = response.json()
    assert data["total_accounts"] == 1
    assert isinstance(data["available_accounts"], int)
    assert "five_hour_reset_at" in data["accounts"][0]
    assert "token" not in str(data)
    assert "email" not in str(data)
    assert response.headers["cache-control"] == "no-store"
    assert client.get("/api/v1/accounts", headers=headers).status_code == 401
    assert client.get("/api/v1/widgets/snapshot", headers=admin_headers).status_code == 401
    assert client.get("/api/v1/widgets/snapshot").status_code == 401


def test_widget_expired_token_rejected(client):
    settings = get_settings()
    token = jwt.encode(
        {"aud": "widget", "role": "widget", "exp": datetime.now(timezone.utc) - timedelta(seconds=1)},
        settings.JWT_SECRET,
        algorithm=settings.JWT_ALGORITHM,
    )
    assert client.get("/api/v1/widgets/snapshot", headers={"Authorization": "Bearer " + token}).status_code == 401


def test_widget_summary_counts_match_authenticated_filter(client, admin_headers, seed_account):
    from app.utils.models.api import ProviderHealth
    from app.utils.postgres import AccountDb
    from app.utils.postgres.base import SessionFactory

    ids = [seed_account(f"widget-{i}") for i in range(3)]
    with SessionFactory() as db:
        accounts = [db.query(AccountDb).filter(AccountDb.id == account_id).one() for account_id in ids]
        accounts[0].provider_health = ProviderHealth.HEALTHY
        accounts[1].provider_health = ProviderHealth.REAUTH_REQUIRED
        accounts[2].provider_health = ProviderHealth.REAUTH_REQUIRED
        accounts[2].authenticated_override = True
        db.commit()
    token = client.post("/api/v1/widgets/token", headers=admin_headers).json()["token"]
    headers = {"Authorization": "Bearer " + token}
    response = client.get("/api/v1/widgets/summary", headers=headers)
    assert response.status_code == 200
    data = response.json()
    assert data["authenticated_accounts"] == 2
    assert data["total_accounts"] == 3
    assert "accounts" not in data
    assert "id" not in data["account"]
    assert response.headers["cache-control"] == "no-store"
    text = client.get("/api/v1/widgets/rainmeter", headers=headers)
    assert text.status_code == 200
    lines = text.text.splitlines()
    assert len(lines) == 7
    assert lines[4:6] == ["2", "3"]
    for path in ["summary", "rainmeter"]:
        assert client.get(f"/api/v1/widgets/{path}").status_code == 401
        assert client.get(f"/api/v1/widgets/{path}", headers=admin_headers).status_code == 401


def test_widget_summary_empty_pool(client, admin_headers):
    token = client.post("/api/v1/widgets/token", headers=admin_headers).json()["token"]
    headers = {"Authorization": "Bearer " + token}
    data = client.get("/api/v1/widgets/summary", headers=headers).json()
    assert data["account"] is None
    assert data["authenticated_accounts"] == data["available_accounts"] == data["total_accounts"] == 0
    lines = client.get("/api/v1/widgets/rainmeter", headers=headers).text.splitlines()
    assert lines[:6] == ["Unknown", "Unknown", "0", "0", "0", "0"]
