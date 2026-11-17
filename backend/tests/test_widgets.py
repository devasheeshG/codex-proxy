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
