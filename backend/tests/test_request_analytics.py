import json
import uuid
from datetime import datetime, timedelta, timezone

import pytest

from app.utils.postgres import ProxyEventDb, UsageRecordDb
from app.utils.postgres.base import SessionFactory
from tests.helpers import stats_section


def test_request_history_counts_percentiles_filters_and_bundle(client, admin_headers):
    users = [client.post("/api/v1/users", headers=admin_headers, json={"name": name}).json()["user"] for name in ("reader-one", "reader-two")]
    ids = [uuid.UUID(u["id"]) for u in users]
    with SessionFactory() as db:

        def add(uid, model, hour, size, *, tps=None, stream_first_token_ms=None, reported=True):
            row = dict(
                id=uuid.uuid4(),
                user_id=uid,
                model=model,
                input_tokens=size,
                output_tokens=size * 2,
                tokens_per_second=tps,
                first_token_ms=9999,  # Legacy arrival-based measurements are excluded.
                stream_first_token_ms=stream_first_token_ms,
                created_at=datetime(2026, 10, 1, hour, tzinfo=timezone.utc),
            )
            if hasattr(UsageRecordDb, "cache_creation_input_tokens"):
                row.update(cache_creation_input_tokens=0, cache_read_input_tokens=0, usage_reported=reported)
            db.add(UsageRecordDb(**row))

        add(ids[0], "model-a", 1, 10, tps=10, stream_first_token_ms=100)
        add(ids[0], "model-a", 1, 100, tps=30, stream_first_token_ms=500)
        add(ids[0], "model-a", 1, 1000, tps=20)
        add(ids[0], "model-a", 1, 0)
        add(ids[0], "model-b", 1, 50, tps=80, stream_first_token_ms=900)
        add(ids[1], "model-a", 1, 9999, tps=60, stream_first_token_ms=200)
        add(ids[0], "inactive-model", 5, 500)
        db.commit()
    params = {"start": "2026-10-01T00:00:00Z", "end": "2026-10-01T04:00:00Z", "user_id": str(ids[0]), "model": "model-a"}
    r = stats_section(client, "activity", headers=admin_headers, params=params)
    assert r.status_code == 200, r.text
    body = r.json()
    point = body["points"][1]
    assert point["requests_by_model"] == {"model-a": 4}
    assert point["requests_by_user"] == {str(ids[0]): 4}
    assert point["model_tps"] == {"model-a": 20}
    assert point["model_tps_by_user"] == {"model-a": {str(ids[0]): 20}}
    assert point["median_first_token_ms_by_user"] == {str(ids[0]): 300}
    assert body["points"][0]["model_tps_by_user"] == {}
    assert body["points"][0]["median_first_token_ms_by_user"] == {}
    assert body["user_names"] == {str(ids[0]): "reader-one"}
    assert point["input_distribution"] == {"samples": 3, "p10": 28.0, "median": 100.0, "p90": 820.0}
    assert point["output_distribution"] == {"samples": 3, "p10": 56.0, "median": 200.0, "p90": 1640.0}
    assert body["points"][0]["input_distribution"] is None
    assert body["points"][0]["requests_by_model"] == {}
    # Dropdown choices ignore the selected model so users can switch between active models.
    lookup = client.get("/api/v1/lookups", headers=admin_headers, params=params)
    assert lookup.status_code == 200, lookup.text
    assert lookup.json()["models"] == ["model-a", "model-b"]
    bundle = client.get("/api/v1/stats/dashboard", headers=admin_headers, params=params)
    assert bundle.status_code == 200, bundle.text
    data = bundle.json()
    assert "distributions" not in data  # Removed panel must not add percentile-query work.
    assert data["activity"] == body
    assert data["overview"]["requests"] == 4
    assert data["model_mix"] is not None and data["thinking_level_mix"] is not None
    assert data["lookups"]["models"] == ["model-a", "model-b"]
    unfiltered = stats_section(
        client, "activity", headers=admin_headers, params={k: v for k, v in params.items() if k not in ("user_id", "model")}
    ).json()
    assert unfiltered["points"][1]["requests_by_model"] == {"model-a": 5, "model-b": 1}
    assert unfiltered["points"][1]["requests_by_user"] == {str(ids[0]): 5, str(ids[1]): 1}
    assert unfiltered["points"][1]["model_tps"] == {"model-a": 30, "model-b": 80}
    assert unfiltered["points"][1]["model_tps_by_user"] == {
        "model-a": {str(ids[0]): 20, str(ids[1]): 60},
        "model-b": {str(ids[0]): 80},
    }
    assert unfiltered["points"][1]["median_first_token_ms_by_user"] == {str(ids[0]): 500, str(ids[1]): 200}
    daily = stats_section(client, "activity", headers=admin_headers, params={**params, "end": "2026-10-04T00:00:00Z"}).json()
    assert daily["granularity"] == "day"
    assert daily["points"][0]["input_distribution"]["median"] == 100
    assert daily["points"][1]["input_distribution"] is None
    assert daily["points"][0]["median_first_token_ms_by_user"] == {str(ids[0]): 300}


@pytest.mark.parametrize(
    "mode,field", [("request", None), ("agent_run", "codex_root_turn_id"), ("conversation", "codex_thread_id"), ("session", "codex_session_id")]
)
def test_event_group_count_and_page_boundaries(client, admin_headers, mode, field):
    now = datetime.now(timezone.utc)
    with SessionFactory() as db:
        for group in range(3):
            for req in range(2):
                for step, kind in enumerate(("request.received", "response.completed")):
                    ids = {key: f"{key}-{group}" for key in ("codex_root_turn_id", "codex_thread_id", "codex_session_id")}
                    values = dict(
                        id=uuid.uuid4(),
                        request_id=f"req_{group}-{req}",
                        event_type=kind,
                        created_at=now + timedelta(seconds=group * 10 + req * 2 + step),
                        metadata_json=json.dumps(ids),
                    )
                    for key, value in ids.items():
                        if hasattr(ProxyEventDb, key):
                            values[key] = value
                    db.add(ProxyEventDb(**values))
        db.commit()
    first = client.get("/api/v1/events", headers=admin_headers, params={"group_by": mode, "limit": 1})
    assert first.status_code == 200, first.text
    second = client.get("/api/v1/events", headers=admin_headers, params={"group_by": mode, "limit": 1, "offset": 1})
    assert second.status_code == 200, second.text
    assert first.json()["total"] == (6 if mode == "request" else 3)
    assert len(first.json()["events"]) == (2 if mode == "request" else 4)
    assert {r["request_id"] for r in first.json()["events"]}.isdisjoint({r["request_id"] for r in second.json()["events"]})
    beyond = client.get("/api/v1/events", headers=admin_headers, params={"group_by": mode, "limit": 1, "offset": 99})
    assert beyond.status_code == 200, beyond.text
    assert beyond.json()["events"] == [] and beyond.json()["total"] == first.json()["total"]


def test_failure_rate_counts_final_event_outcomes_once_and_scopes_to_request_start(client, admin_headers):
    users = [
        client.post("/api/v1/users", headers=admin_headers, json={"name": name}).json()["user"]
        for name in ("primary-user", "other-user", "failure-only-user")
    ]
    primary, other, failure_only = (uuid.UUID(user["id"]) for user in users)
    deleted = uuid.uuid4()
    pooled_account = uuid.uuid4()
    start = datetime(2026, 10, 1, tzinfo=timezone.utc)

    with SessionFactory.begin() as db:

        def event(
            rid, kind, minute, *, user=primary, model="model-a", status=None, outcome=None, account_id=None, fallback_provider_id=None, **metadata
        ):
            db.add(
                ProxyEventDb(
                    id=uuid.uuid4(),
                    request_id=rid,
                    user_id=user,
                    event_type=kind,
                    created_at=start + timedelta(minutes=minute),
                    status_code=status,
                    account_id=account_id,
                    fallback_provider_id=fallback_provider_id,
                    metadata_json=json.dumps({"model": model, "request_outcome": outcome, **metadata}),
                )
            )

        event("recovered", "request.received", 5)
        event("recovered", "account.transient_error", 6, account_id=pooled_account)
        event("recovered", "response.completed", 7, account_id=uuid.uuid4())
        event("fallback-success", "request.received", 7)
        event("fallback-success", "fallback.attempt", 8)
        event("fallback-success", "fallback.attempt", 9)
        event("fallback-success", "response.completed", 10)
        event("fallback-then-pool", "request.received", 10)
        event("fallback-then-pool", "fallback.attempt", 11)
        event("fallback-then-pool", "response.completed", 12, account_id=pooled_account)
        event("exhausted", "request.received", 8)
        event("exhausted", "request.exhausted", 9, status=503)
        event("exhausted", "request.exhausted", 10, status=503)
        event("exhausted", "account.busy", 8, account_id=pooled_account)
        event("failed-stream", "request.received", 59)
        event("failed-stream", "response.returned", 60, status=200, outcome="pending")
        event("failed-stream", "response.failed", 122, status=200, account_id=pooled_account)
        event("legacy-exhaustion", "request.received", 58)
        event("legacy-exhaustion", "account.transient_error", 59, account_id=pooled_account, failure_class="pre_output_provider_failure")
        event("legacy-exhaustion", "response.failed", 62, status=200, account_id=pooled_account)
        event("recovered-then-failed", "request.received", 42)
        event("recovered-then-failed", "account.transient_error", 43, account_id=pooled_account, failure_class="pre_output_provider_failure")
        event("recovered-then-failed", "response.failed", 45, status=200, account_id=pooled_account, pool_exhausted=False)
        event("http-error", "request.received", 14)
        event("http-error", "response.returned", 15, status=400)
        event("pending", "request.received", 16)
        event("pending", "fallback.attempt", 17)
        event("pending", "response.returned", 18, status=200, outcome="pending")
        event("no-outcome", "request.received", 18)
        event("outside-window", "request.received", -2)
        event("outside-window", "response.failed", 1)
        event("other-model", "request.received", 20, user=other, model="model-b")
        event("other-model", "fallback.attempt", 20, user=other, model="model-b")
        event("other-model", "response.interrupted", 21, user=other, model="model-b", status=200, outcome="failed", fallback_provider_id=uuid.uuid4())
        event("second-user", "request.received", 22, user=other)
        event("second-user", "response.returned", 23, user=other, status=200, fallback_provider_id=uuid.uuid4())
        event("only-fails", "request.received", 24, user=failure_only)
        event("only-fails", "request.exhausted", 25, user=failure_only, status=503)
        # Deleted users can leave historical operational events behind.
        event("deleted-user", "request.received", 26, user=deleted)
        event("deleted-user", "request.exhausted", 27, user=deleted, status=503)
        event("unattributed", "request.received", 26, user=None)
        event("unattributed", "response.failed", 27, user=None)
        # A usage row on a failed request must not add a second request.
        db.add(
            UsageRecordDb(
                id=uuid.uuid4(),
                user_id=primary,
                request_id="failed-stream",
                model="model-a",
                input_tokens=0,
                output_tokens=0,
                created_at=start + timedelta(minutes=122),
            )
        )

    params = {"start": start.isoformat(), "end": (start + timedelta(hours=2)).isoformat()}
    response = client.get("/api/v1/stats/dashboard", headers=admin_headers, params=params)
    assert response.status_code == 200, response.text
    activity = response.json()["activity"]
    assert activity["points"][0]["request_outcomes_by_user"] == {
        str(primary): {"failed": 5, "total": 8},
        str(other): {"failed": 0, "total": 2},
        str(failure_only): {"failed": 1, "total": 1},
    }
    assert activity["user_names"][str(failure_only)] == "failure-only-user"
    assert str(deleted) not in activity["user_names"]
    assert activity["points"][1]["request_outcomes_by_user"] == {}
    assert activity["points"][0]["fallback_requests_by_user"] == {str(primary): 3, str(other): 1}
    assert activity["points"][0]["pooled_failure_requests_by_user"] == {
        str(primary): 3,
        str(other): 1,
        str(failure_only): 1,
    }
    assert activity["points"][1]["pooled_failure_requests_by_user"] == {}

    filtered = stats_section(client, "activity", headers=admin_headers, params={**params, "user_id": str(primary), "model": "model-a"}).json()
    assert filtered["points"][0]["request_outcomes_by_user"] == {str(primary): {"failed": 5, "total": 8}}
    assert filtered["points"][0]["fallback_requests_by_user"] == {str(primary): 3}
    assert filtered["points"][0]["pooled_failure_requests_by_user"] == {str(primary): 3}

    all_time = stats_section(client, "activity", headers=admin_headers, params={"end": params["end"], "user_id": str(failure_only)}).json()
    assert all_time["points"][0]["ts"] == start.isoformat()
    assert all_time["points"][0]["request_outcomes_by_user"] == {str(failure_only): {"failed": 1, "total": 1}}
