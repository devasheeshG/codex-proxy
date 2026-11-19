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
    assert data["authenticated_accounts"] == 1
    assert data["total_accounts"] == 3
    assert "accounts" not in data
    assert "id" not in data["account"]
    assert response.headers["cache-control"] == "no-store"
    text = client.get("/api/v1/widgets/rainmeter", headers=headers)
    assert text.status_code == 200
    lines = text.text.splitlines()
    assert len(lines) == 7
    assert lines[4:6] == ["1", "3"]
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
    assert lines[:6] == ["0.0%", "0.0%", "0", "0", "0", "0"]


def test_widget_pool_averages_exclude_disabled_unauthenticated_and_unknown(client, admin_headers, seed_account):
    from app.utils.models.api import AccountStatus, ProviderHealth
    from app.utils.postgres import AccountDb
    from app.utils.postgres.base import SessionFactory

    ids = [seed_account(f"average-{i}") for i in range(5)]
    future = datetime.now(timezone.utc) + timedelta(hours=1)
    with SessionFactory() as db:
        rows = [db.query(AccountDb).filter(AccountDb.id == account_id).one() for account_id in ids]
        for row, value in zip(rows, [0.2, 0.6, 1.0, 1.0, None], strict=True):
            row.provider_health = ProviderHealth.HEALTHY
            row.five_hour_used_pct = value
            row.weekly_used_pct = value
            row.five_hour_reset_at = future
            row.weekly_reset_at = future + timedelta(days=1)
            if hasattr(row, "reset_credits_available"):
                row.reset_credits_available = 2
        rows[2].status = AccountStatus.DISABLED
        rows[3].provider_health = ProviderHealth.REAUTH_REQUIRED
        rows[1].five_hour_reset_at = future + timedelta(hours=2)
        db.commit()
    token = client.post("/api/v1/widgets/token", headers=admin_headers).json()["token"]
    headers = {"Authorization": "Bearer " + token}
    data = client.get("/api/v1/widgets/summary", headers=headers).json()
    assert data["five_hour_used_pct"] == 0.4
    assert data["weekly_used_pct"] == 0.4
    assert datetime.fromisoformat(data["five_hour_reset_at"]) == future
    assert datetime.fromisoformat(data["weekly_reset_at"]) == future + timedelta(days=1)
    assert data["reset_credits_available"] == 6
    lines = client.get("/api/v1/widgets/rainmeter?layout=wide", headers=headers).text.splitlines()
    assert len(lines) == 9
    assert lines[:2] == ["40.0%", "40.0%"]
    assert lines[8] == str(6)


def test_widget_unknown_usage_and_past_resets_are_not_advertised(client, admin_headers, seed_account):
    from app.utils.models.api import ProviderHealth
    from app.utils.postgres import AccountDb
    from app.utils.postgres.base import SessionFactory

    account_id = seed_account("stale-widget")
    with SessionFactory() as db:
        row = db.query(AccountDb).filter(AccountDb.id == account_id).one()
        row.provider_health = ProviderHealth.HEALTHY
        row.five_hour_used_pct = None
        row.weekly_used_pct = 0.0
        row.five_hour_reset_at = datetime.now(timezone.utc) + timedelta(hours=1)
        row.weekly_reset_at = datetime.now(timezone.utc) - timedelta(hours=1)
        db.commit()
    token = client.post("/api/v1/widgets/token", headers=admin_headers).json()["token"]
    data = client.get("/api/v1/widgets/summary", headers={"Authorization": "Bearer " + token}).json()
    assert data["five_hour_used_pct"] == 0.0
    assert data["weekly_used_pct"] == 0.0
    assert data["five_hour_reset_at"] is None
    assert data["weekly_reset_at"] is None


def test_widget_matches_dashboard_with_weekly_exhaustion_and_auth_override(client, admin_headers, seed_account):
    from app.utils.models.api import ProviderHealth
    from app.utils.postgres import AccountDb
    from app.utils.postgres.base import SessionFactory

    ids = [seed_account(f"parity-{i}") for i in range(3)]
    with SessionFactory() as db:
        accounts = [db.query(AccountDb).filter(AccountDb.id == item).one() for item in ids]
        for a in accounts:
            a.provider_health = ProviderHealth.HEALTHY
            a.five_hour_used_pct = 0.2
            a.weekly_used_pct = 0.0
        accounts[0].weekly_used_pct = 1.0
        accounts[2].provider_health = ProviderHealth.REAUTH_REQUIRED
        accounts[2].authenticated_override = True
        db.commit()
    token = client.post("/api/v1/widgets/token", headers=admin_headers).json()["token"]
    widget = client.get("/api/v1/widgets/summary", headers={"Authorization": "Bearer " + token}).json()
    dashboard = client.get("/api/v1/stats/overview", headers=admin_headers).json()
    assert dashboard["five_hour_average_pct"] == 60.0
    assert widget["five_hour_used_pct"] == 0.6
    assert widget["account"]["five_hour_used_pct"] == 0.6
    for window in ["five_hour", "weekly"]:
        assert round(widget[f"{window}_used_pct"] * 100, 2) == dashboard[f"{window}_average_pct"]
        assert widget[f"{window}_reset_at"] == dashboard[f"{window}_reset_at"]


def test_widget_authenticated_count_excludes_disabled_reauth_and_expired(client, admin_headers, seed_account):
    from datetime import datetime, timedelta, timezone

    from app.utils.models.api import AccountStatus, ProviderHealth
    from app.utils.postgres import AccountDb
    from app.utils.postgres.base import SessionFactory

    ids = [seed_account(f"count-{i}") for i in range(4)]
    with SessionFactory() as db:
        rows = [db.get(AccountDb, i) for i in ids]
        rows[1].status = AccountStatus.DISABLED
        rows[2].provider_health = ProviderHealth.REAUTH_REQUIRED
        rows[3].expires_at = datetime.now(timezone.utc) - timedelta(minutes=1)
        db.commit()
    token = client.post("/api/v1/widgets/token", headers=admin_headers).json()["token"]
    data = client.get("/api/v1/widgets/summary", headers={"Authorization": "Bearer " + token}).json()
    assert data["total_accounts"] == 4
    assert data["authenticated_accounts"] == 1
