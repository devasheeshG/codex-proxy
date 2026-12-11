# Path: app/routes/stats.py
# Description: Dashboard statistics -- overview counts, the paginated usage log, and activity analytics
#              (daily/hourly series, hour-of-day distribution, per-user rollups). All accept an optional
#              [start, end) range over UsageRecord.created_at; each endpoint applies a sensible default
#              when a bound is omitted. Admin-only.

import uuid
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta, timezone
from typing import Dict, List, Optional, Tuple

from fastapi import APIRouter, Depends
from sqlalchemy import JSON, and_, case, cast, exists, func, select
from sqlalchemy.orm import Session

from app.logger import get_logger
from app.utils import security, usage
from app.utils.events import FAILED_REQUEST_EVENTS, REQUEST_OUTCOME_EVENTS
from app.utils.models.api import (
    ActivityPoint,
    ActivityResponse,
    ByUserResponse,
    DistributionResponse,
    HourlyPoint,
    HourlyResponse,
    HourlyUser,
    HourlyUserSlice,
    ListUsageRequest,
    ListUsageResponse,
    OverviewResponse,
    PercentileBreakdown,
    TimeRange,
    UsageRecord,
    UserUsage,
)
from app.utils.models.api.stats import (
    ModelMixResponse,
    ModelSlice,
    ThinkingLevelMixResponse,
    ThinkingLevelSlice,
    UserModelMix,
    UserThinkingLevelMix,
)
from app.utils.pool_quota import pool_quota_metrics
from app.utils.postgres import AccountDb, ApiKeyDb, OpenAIFallbackDb, ProxyEventDb, UsageRecordDb, UserDb, get_db

# Get the logger
logger = get_logger()

router = APIRouter(tags=["Stats"], prefix="/stats")


def _tokens_sum():
    return usage.token_sum_expr()


def _routed_model_expr():
    """Use the proxy's routed model for presentation, falling back for legacy rows.

    Usage records intentionally retain the model label reported by the provider
    because pricing and accounting consume that value. Dashboard model analytics
    must instead describe what the proxy routed, which is stored on the terminal
    response event.
    """
    event_model = (
        select(func.json_extract_path_text(cast(ProxyEventDb.metadata_json, JSON), "model"))
        .where(
            ProxyEventDb.request_id == UsageRecordDb.request_id,
            ProxyEventDb.event_type == "response.returned",
        )
        .order_by(ProxyEventDb.created_at.desc())
        .limit(1)
        .correlate(UsageRecordDb)
        .scalar_subquery()
    )
    return func.coalesce(event_model, UsageRecordDb.model)


def _request_start_scope(rng: TimeRange) -> list:
    event = ProxyEventDb
    scope = [event.event_type == "request.received", event.user_id.is_not(None)]
    if rng.user_id is not None:
        scope.append(event.user_id == rng.user_id)
    if rng.model:
        scope.append(func.json_extract_path_text(cast(event.metadata_json, JSON), "model") == rng.model.strip())
    return scope


def _request_outcome_rows(db: Session, rng: TimeRange, start: datetime, end: datetime, granularity: str):
    """Bucket each finalized request at the time it arrived, independent of usage recording."""
    event = ProxyEventDb
    starts = (
        select(event.request_id, event.user_id, event.created_at)
        .where(*_request_start_scope(rng), event.created_at >= start, event.created_at < end)
        .distinct(event.request_id)
        .order_by(event.request_id, event.created_at, event.id)
        .cte("request_starts")
    )
    # Use the same latest-outcome ordering as Events. A later success
    # supersedes an earlier failure. An initial streaming 200 can be pending.
    outcome = (
        select(event.request_id, event.event_type, event.status_code, event.metadata_json, event.account_id, event.fallback_provider_id)
        .join(starts, starts.c.request_id == event.request_id)
        .where(event.created_at >= start, event.event_type.in_(REQUEST_OUTCOME_EVENTS))
        .distinct(event.request_id)
        .order_by(event.request_id, event.created_at.desc(), event.id.desc())
        .subquery()
    )
    stored = func.json_extract_path_text(cast(outcome.c.metadata_json, JSON), "request_outcome")
    interrupted = outcome.c.event_type == "response.interrupted"
    # A client cancellation or disconnect can interrupt a stream before its
    # terminal event. The event alone does not establish server failure.
    result = case(
        # (interrupted, "failed"),  # Counting interruptions as failures is disabled.
        (interrupted, "interrupted"),
        (outcome.c.event_type == "response.completed", "succeeded"),
        (outcome.c.event_type.in_(FAILED_REQUEST_EVENTS) | (outcome.c.status_code >= 400), "failed"),
        (stored.in_(("failed", "succeeded", "pending")), stored),
        (outcome.c.status_code < 400, "succeeded"),
        else_="pending",
    )
    # A request can reach fallback and still recover through the pool. Use
    # the final route and count only finalized requests in this bucket.
    left_pool = exists(
        select(1).where(
            event.request_id == starts.c.request_id,
            event.event_type.in_(("fallback.attempt", "request.exhausted")),
            event.created_at >= starts.c.created_at,
        )
    )
    # Older stream-recovery failures lack the explicit exhaustion flag.
    # Infer exhaustion only from a failed stream with pool recovery events.
    exhausted = func.json_extract_path_text(cast(outcome.c.metadata_json, JSON), "pool_exhausted")
    legacy_pool_recovery = exists(
        select(1).where(
            event.request_id == starts.c.request_id,
            event.created_at >= starts.c.created_at,
            event.event_type == "account.transient_error",
            event.account_id.is_not(None),
            func.json_extract_path_text(cast(event.metadata_json, JSON), "failure_class") == "pre_output_provider_failure",
        )
    )
    stream_pool_exhausted = (outcome.c.event_type == "response.failed") & (
        (exhausted == "true") | (exhausted.is_(None) & outcome.c.account_id.is_not(None) & legacy_pool_recovery)
    )
    pool_succeeded = (result == "succeeded") & outcome.c.account_id.is_not(None)
    # Previous pooled classification also counted interruptions after fallback.
    # pool_failed = (left_pool | outcome.c.fallback_provider_id.is_not(None) | stream_pool_exhausted) & ~pool_succeeded
    pool_failed = (left_pool | outcome.c.fallback_provider_id.is_not(None) | stream_pool_exhausted) & ~pool_succeeded & ~interrupted
    bucket = func.date_trunc(granularity, starts.c.created_at)
    return db.execute(
        select(
            bucket.label("bucket"),
            starts.c.user_id,
            UserDb.name,
            func.count().filter(result == "failed").label("failed"),
            func.count().filter(pool_failed).label("pooled_failed"),
            func.count().label("total"),
        )
        .select_from(starts)
        .join(outcome, outcome.c.request_id == starts.c.request_id)
        .join(UserDb, UserDb.id == starts.c.user_id)
        .where(result.in_(("succeeded", "failed", "interrupted")))
        .group_by(bucket, starts.c.user_id, UserDb.name)
    ).all()


def _fallback_rows(db: Session, rng: TimeRange, start: datetime, end: datetime, granularity: str):
    event = ProxyEventDb
    rows = (
        select(event.request_id, event.user_id, event.created_at)
        .where(
            event.event_type == "fallback.attempt",
            event.user_id.is_not(None),
            event.created_at >= start,
            event.created_at < end,
            *([event.user_id == rng.user_id] if rng.user_id is not None else []),
            *([func.json_extract_path_text(cast(event.metadata_json, JSON), "model") == rng.model.strip()] if rng.model else []),
        )
        .distinct(event.request_id)
        .order_by(event.request_id, event.created_at, event.id)
        .cte("fallback_requests")
    )
    bucket = func.date_trunc(granularity, rows.c.created_at)
    return db.execute(
        select(bucket.label("bucket"), rows.c.user_id, UserDb.name, func.count().label("requests"))
        .select_from(rows)
        .join(UserDb, UserDb.id == rows.c.user_id)
        .group_by(bucket, rows.c.user_id, UserDb.name)
    ).all()


def _scope_clauses(
    start: Optional[datetime],
    end: Optional[datetime],
    user_id: Optional[uuid.UUID] = None,
    model: Optional[str] = None,
) -> List:
    """WHERE clauses scoping the stats queries: the [start, end) window (each bound optional) plus an optional
    user filter. count_tokens calls are no longer recorded so no model-null exclusion is needed.
    """
    clauses: List = []
    if start is not None:
        clauses.append(UsageRecordDb.created_at >= start)
    if end is not None:
        clauses.append(UsageRecordDb.created_at < end)
    if user_id is not None:
        clauses.append(UsageRecordDb.user_id == user_id)
    if model:
        clauses.append(UsageRecordDb.model == model.strip())
    return clauses


@router.get(
    "/overview",
    response_model=OverviewResponse,
    responses={
        200: {"description": "Overview retrieved successfully"},
        401: {"description": "Admin authentication required"},
    },
)
def overview(
    rng: TimeRange = Depends(TimeRange.get_request),  # noqa: B008
    _: str = Depends(security.require_admin),  # noqa: B008
    db: Session = Depends(get_db),  # noqa: B008
) -> OverviewResponse:
    """Headline account/user/key counts plus tokens, request volume, and API-equivalent value over the range.

    With no range the usage figures default to month-to-date. The account/user/key counts are pool inventory and
    are never range-filtered.
    """
    now = datetime.now(timezone.utc)
    start, end = rng.start, rng.end
    if start is None and end is None:
        start = now.replace(day=1, hour=0, minute=0, second=0, microsecond=0)
    clauses = _scope_clauses(start, end, rng.user_id, rng.model)

    requests = db.query(UsageRecordDb).filter(*clauses).count()
    average_tps_value = db.query(func.avg(UsageRecordDb.tokens_per_second)).filter(*clauses).scalar()

    in_tok, out_tok, cached_in_tok, cost = (
        db.query(
            usage.input_tokens_sum_expr(),
            usage.output_tokens_sum_expr(),
            func.coalesce(func.sum(UsageRecordDb.cached_input_tokens), 0),
            func.coalesce(func.sum(usage.record_cost_expr()), 0.0),
        )
        .filter(*clauses)
        .one()
    )
    in_tok, out_tok, cached_in_tok = int(in_tok or 0), int(out_tok or 0), int(cached_in_tok or 0)
    cost = float(cost or 0.0)

    accounts = db.query(AccountDb).all()
    quota = pool_quota_metrics(accounts, now)
    active_accounts = quota["active_accounts"]
    usable_accounts = quota["usable_accounts"]
    five_hour_average_pct = quota["five_hour_average_pct"]
    weekly_average_pct = quota["weekly_average_pct"]
    monthly_average_pct = quota["monthly_average_pct"]
    five_hour_reset_at = quota["five_hour_reset_at"]
    weekly_reset_at = quota["weekly_reset_at"]
    monthly_reset_at = quota["monthly_reset_at"]
    pool_used_pct = quota["pool_used_pct"]
    pool_remaining_pct = quota["pool_remaining_pct"]

    total_flow = in_tok + out_tok
    input_rate_pct = round(in_tok / total_flow * 100.0, 2) if total_flow > 0 else 0.0
    output_rate_pct = round(out_tok / total_flow * 100.0, 2) if total_flow > 0 else 0.0
    cache_hit_rate = min(cached_in_tok, in_tok) / in_tok if in_tok > 0 else 0.0

    return OverviewResponse(
        total_accounts=len(accounts),
        active_accounts=len(active_accounts),
        usable_accounts=len(usable_accounts),
        total_reset_credits_available=sum(max(0, account.reset_credits_available or 0) for account in active_accounts),
        five_hour_average_pct=five_hour_average_pct,
        weekly_average_pct=weekly_average_pct,
        monthly_average_pct=monthly_average_pct,
        five_hour_reset_at=five_hour_reset_at,
        weekly_reset_at=weekly_reset_at,
        monthly_reset_at=monthly_reset_at,
        pool_used_pct=pool_used_pct,
        pool_remaining_pct=pool_remaining_pct,
        total_users=db.query(UserDb).count(),
        active_users=db.query(UserDb).filter(UserDb.active.is_(True)).count(),
        total_keys=db.query(ApiKeyDb).count(),
        tokens=in_tok + out_tok,
        input_tokens=in_tok,
        output_tokens=out_tok,
        cached_input_tokens=cached_in_tok,
        input_output_ratio=round(in_tok / out_tok, 4) if out_tok > 0 else None,
        cache_hit_rate=round(cache_hit_rate, 6),
        input_rate_pct=input_rate_pct,
        output_rate_pct=output_rate_pct,
        cache_hit_rate_pct=round(cache_hit_rate * 100.0, 2),
        api_equivalent_cost_usd=round(cost, 2),
        requests=requests,
        average_tps=round(float(average_tps_value), 2) if average_tps_value is not None else None,
    )


def _usage_rows(db: Session, rng: TimeRange, limit: Optional[int] = None, offset: int = 0):
    """Usage-log rows (newest first) joined to user/key/account labels, filtered to the range."""
    query = (
        db.query(
            UsageRecordDb,
            UserDb.name,
            ApiKeyDb.label,
            AccountDb.label,
            OpenAIFallbackDb.label,
        )
        .outerjoin(UserDb, UsageRecordDb.user_id == UserDb.id)
        .outerjoin(ApiKeyDb, UsageRecordDb.api_key_id == ApiKeyDb.id)
        .outerjoin(AccountDb, UsageRecordDb.account_id == AccountDb.id)
        .outerjoin(OpenAIFallbackDb, UsageRecordDb.fallback_provider_id == OpenAIFallbackDb.id)
        .filter(*_scope_clauses(rng.start, rng.end, rng.user_id, rng.model))
        .order_by(UsageRecordDb.created_at.desc())
        .offset(offset)
    )
    if limit is not None:
        query = query.limit(limit)
    return query.all()


@router.get(
    "/usage",
    response_model=ListUsageResponse,
    responses={
        200: {"description": "Usage log retrieved successfully"},
        401: {"description": "Admin authentication required"},
    },
)
def usage_log(
    request: ListUsageRequest = Depends(ListUsageRequest.get_request),  # noqa: B008
    _: str = Depends(security.require_admin),  # noqa: B008
    db: Session = Depends(get_db),  # noqa: B008
) -> ListUsageResponse:
    """Request log over the range, newest first, each row carrying the user name, key label, and account label."""
    rng = TimeRange(start=request.start, end=request.end, user_id=request.user_id, model=request.model)
    total = db.query(UsageRecordDb).filter(*_scope_clauses(rng.start, rng.end, rng.user_id, rng.model)).count()
    rows = _usage_rows(db, rng, limit=request.limit, offset=request.offset)
    items = [
        UsageRecord.from_db(
            record,
            user_name,
            key_label,
            account_label,
            fallback_provider_label,
        )
        for record, user_name, key_label, account_label, fallback_provider_label in rows
    ]
    return ListUsageResponse(items=items, total=total, limit=request.limit, offset=request.offset)


@router.get(
    "/activity",
    response_model=ActivityResponse,
    responses={
        200: {"description": "Activity series retrieved successfully"},
        401: {"description": "Admin authentication required"},
    },
)
def activity(
    rng: TimeRange = Depends(TimeRange.get_request),  # noqa: B008
    _: str = Depends(security.require_admin),  # noqa: B008
    db: Session = Depends(get_db),  # noqa: B008
) -> ActivityResponse:
    """Requests and tokens bucketed over the range, zero-filled. Short windows (<=2 days) bucket by hour, longer by day."""

    def _utc(dt: datetime) -> datetime:
        return dt if dt.tzinfo is not None else dt.replace(tzinfo=timezone.utc)

    now = datetime.now(timezone.utc)
    end = _utc(rng.end) if rng.end is not None else now
    if rng.start is not None:
        start = _utc(rng.start)
    elif rng.end is not None:
        # An explicit end with no start is the dashboard's "All time" range. Anchor the
        # series at the first matching request instead of silently truncating it to 30 days.
        earliest = db.query(func.min(UsageRecordDb.created_at)).filter(*_scope_clauses(None, end, rng.user_id, rng.model)).scalar()
        earliest_event = (
            db.query(func.min(ProxyEventDb.created_at))
            .join(UserDb, UserDb.id == ProxyEventDb.user_id)
            .filter(*_request_start_scope(rng), ProxyEventDb.created_at < end)
            .scalar()
        )
        first_seen = [value for value in (earliest, earliest_event) if value is not None]
        start = min(map(_utc, first_seen)) if first_seen else end - timedelta(days=1)
    else:
        start = end - timedelta(days=30)
    if end <= start:
        end = start + timedelta(days=1)

    # Pick a granularity so a short window isn't collapsed into one or two bars.
    by_hour = (end - start) <= timedelta(days=2)
    granularity = "hour" if by_hour else "day"
    unit = timedelta(hours=1) if by_hour else timedelta(days=1)

    def floor(dt: datetime) -> datetime:
        if by_hour:
            return dt.replace(minute=0, second=0, microsecond=0)
        return dt.replace(hour=0, minute=0, second=0, microsecond=0)

    bucket_col = func.date_trunc(granularity, UsageRecordDb.created_at)
    scope = _scope_clauses(start, end, rng.user_id, rng.model)
    measured = [UsageRecordDb.input_tokens + UsageRecordDb.output_tokens > 0]
    # Compute all three percentiles together: one ordered-set transition per
    # token column, alongside volume totals in the same bucket scan.
    rows = (
        db.query(
            bucket_col.label("bucket"),
            _tokens_sum().label("tokens"),
            func.count(UsageRecordDb.id).label("requests"),
            func.count(UsageRecordDb.id).filter(*measured).label("samples"),
            func.percentile_cont([0.1, 0.5, 0.9]).within_group(UsageRecordDb.input_tokens).filter(*measured).label("input_quantiles"),
            func.percentile_cont([0.1, 0.5, 0.9]).within_group(UsageRecordDb.output_tokens).filter(*measured).label("output_quantiles"),
        )
        .filter(*scope)
        .group_by(bucket_col)
        .all()
    )
    # Counts and TPS share the same model/bucket grouping. Missing TPS stays
    # null while request counts still include requests without measured usage.
    model_rows = (
        db.query(
            bucket_col.label("bucket"),
            UsageRecordDb.model,
            func.count(UsageRecordDb.id).label("requests"),
            func.avg(UsageRecordDb.tokens_per_second).filter(UsageRecordDb.tokens_per_second > 0).label("average_tps"),
        )
        .filter(*scope)
        .group_by(bucket_col, UsageRecordDb.model)
        .all()
    )
    user_rows = (
        db.query(
            bucket_col.label("bucket"),
            UsageRecordDb.user_id,
            UserDb.name,
            func.count(UsageRecordDb.id).label("requests"),
            func.percentile_cont(0.5).within_group(UsageRecordDb.stream_first_token_ms).label("median_first_token_ms"),
        )
        .join(UserDb, UsageRecordDb.user_id == UserDb.id)
        .filter(*scope)
        .group_by(bucket_col, UsageRecordDb.user_id, UserDb.name)
        .all()
    )
    user_model_tps_rows = (
        db.query(
            bucket_col.label("bucket"),
            UsageRecordDb.model,
            UsageRecordDb.user_id,
            func.avg(UsageRecordDb.tokens_per_second).label("average_tps"),
        )
        .join(UserDb, UsageRecordDb.user_id == UserDb.id)
        .filter(*scope, UsageRecordDb.tokens_per_second > 0)
        .group_by(bucket_col, UsageRecordDb.model, UsageRecordDb.user_id)
        .all()
    )

    def key(value: datetime) -> datetime:
        return floor(value).replace(tzinfo=None)

    by_bucket = {key(row.bucket): row for row in rows}
    model_counts, tps_by_bucket = {}, {}
    for row in model_rows:
        model_counts.setdefault(key(row.bucket), {})[row.model] = int(row.requests)
        if row.average_tps is not None:
            tps_by_bucket.setdefault(key(row.bucket), {})[row.model] = round(float(row.average_tps), 2)
    user_counts, user_names, user_first_token = {}, {}, {}
    for row in user_rows:
        uid = str(row.user_id)
        bucket_key = key(row.bucket)
        user_counts.setdefault(bucket_key, {})[uid] = int(row.requests)
        if row.median_first_token_ms is not None:
            user_first_token.setdefault(bucket_key, {})[uid] = round(float(row.median_first_token_ms), 3)
        user_names[uid] = row.name
    user_model_tps = {}
    for row in user_model_tps_rows:
        user_model_tps.setdefault(key(row.bucket), {}).setdefault(row.model, {})[str(row.user_id)] = round(float(row.average_tps), 2)

    request_outcomes, pooled_failure_counts = {}, {}
    for row in _request_outcome_rows(db, rng, start, end, granularity):
        uid = str(row.user_id)
        request_outcomes.setdefault(key(row.bucket), {})[uid] = {"failed": row.failed, "total": row.total}
        if row.pooled_failed:
            pooled_failure_counts.setdefault(key(row.bucket), {})[uid] = int(row.pooled_failed)
        user_names.setdefault(uid, row.name)
    fallback_counts = {}
    for row in _fallback_rows(db, rng, start, end, granularity):
        uid = str(row.user_id)
        fallback_counts.setdefault(key(row.bucket), {})[uid] = int(row.requests)
        user_names.setdefault(uid, row.name)

    def distribution_values(row, side):
        if row is None or not row.samples:
            return None
        quantiles = getattr(row, f"{side}_quantiles")
        return {"samples": int(row.samples), "p10": float(quantiles[0]), "median": float(quantiles[1]), "p90": float(quantiles[2])}

    points = []
    cursor = floor(start)
    while cursor < end:
        bucket_key = cursor.replace(tzinfo=None)
        row = by_bucket.get(bucket_key)
        points.append(
            ActivityPoint(
                ts=cursor.astimezone(timezone.utc).isoformat(),
                requests=int(row.requests) if row is not None else 0,
                tokens=int(row.tokens or 0) if row is not None else 0,
                model_tps=tps_by_bucket.get(bucket_key, {}),
                model_tps_by_user=user_model_tps.get(bucket_key, {}),
                median_first_token_ms_by_user=user_first_token.get(bucket_key, {}),
                requests_by_model=model_counts.get(bucket_key, {}),
                requests_by_user=user_counts.get(bucket_key, {}),
                request_outcomes_by_user=request_outcomes.get(bucket_key, {}),
                fallback_requests_by_user=fallback_counts.get(bucket_key, {}),
                pooled_failure_requests_by_user=pooled_failure_counts.get(bucket_key, {}),
                input_distribution=distribution_values(row, "input"),
                output_distribution=distribution_values(row, "output"),
            )
        )
        cursor += unit
    return ActivityResponse(granularity=granularity, points=points, user_names=user_names)


@router.get(
    "/hourly",
    response_model=HourlyResponse,
    responses={
        200: {"description": "Hour-of-day distribution retrieved successfully"},
        401: {"description": "Admin authentication required"},
    },
)
def hourly(
    rng: TimeRange = Depends(TimeRange.get_request),  # noqa: B008
    _: str = Depends(security.require_admin),  # noqa: B008
    db: Session = Depends(get_db),  # noqa: B008
) -> HourlyResponse:
    """Request and token totals bucketed by hour of day (0..23, UTC) over the range -- shows peak hours.

    Includes a per-user breakdown so the frontend can render stacked bars.
    """
    hour_col = func.extract("hour", UsageRecordDb.created_at)
    clauses = _scope_clauses(rng.start, rng.end, rng.user_id, rng.model)

    totals = (
        db.query(hour_col.label("hour"), _tokens_sum().label("tokens"), func.count(UsageRecordDb.id).label("requests"))
        .filter(*clauses)
        .group_by(hour_col)
        .all()
    )
    by_hour = {int(row.hour): (int(row.tokens or 0), int(row.requests or 0)) for row in totals}

    per_user_rows = (
        db.query(
            hour_col.label("hour"),
            UserDb.id.label("user_id"),
            UserDb.name.label("user_name"),
            func.count(UsageRecordDb.id).label("requests"),
        )
        .join(UserDb, UsageRecordDb.user_id == UserDb.id)
        .filter(*clauses)
        .group_by(hour_col, UserDb.id, UserDb.name)
        .all()
    )

    user_hour: Dict[Tuple[int, str], HourlyUserSlice] = {}
    seen_users: Dict[str, str] = {}
    for row in per_user_rows:
        h = int(row.hour)
        uid = str(row.user_id)
        seen_users[uid] = row.user_name
        user_hour[(h, uid)] = HourlyUserSlice(user_id=row.user_id, user_name=row.user_name, requests=int(row.requests or 0))

    user_roster = sorted(seen_users.items(), key=lambda kv: kv[1])

    points = []
    for hour in range(24):
        tokens, requests = by_hour.get(hour, (0, 0))
        slices = [user_hour[(hour, uid)] for uid, _ in user_roster if (hour, uid) in user_hour]
        points.append(HourlyPoint(hour=hour, requests=requests, tokens=tokens, by_user=slices))

    users = [HourlyUser(user_id=uuid.UUID(uid), user_name=name) for uid, name in user_roster]
    return HourlyResponse(points=points, users=users)


@router.get(
    "/by-user",
    response_model=ByUserResponse,
    responses={
        200: {"description": "Per-user usage retrieved successfully"},
        401: {"description": "Admin authentication required"},
    },
)
def by_user(
    rng: TimeRange = Depends(TimeRange.get_request),  # noqa: B008
    _: str = Depends(security.require_admin),  # noqa: B008
    db: Session = Depends(get_db),  # noqa: B008
) -> ByUserResponse:
    """Per-user totals (tokens, requests, last activity) over the range, busiest first.

    The range condition lives in the JOIN (not WHERE) so every user is still listed when no user filter is selected,
    with sums limited to the window. A user filter narrows the roster itself to prevent unrelated zero-usage users.
    """
    join_on = and_(UsageRecordDb.user_id == UserDb.id, *_scope_clauses(rng.start, rng.end, rng.user_id, rng.model))
    query = db.query(
        UserDb.id.label("user_id"),
        UserDb.name.label("user_name"),
        _tokens_sum().label("tokens"),
        func.count(UsageRecordDb.id).label("requests"),
        func.max(UsageRecordDb.created_at).label("last_used_at"),
        func.coalesce(func.sum(UsageRecordDb.input_tokens), 0).label("input_tokens"),
        func.coalesce(func.sum(UsageRecordDb.output_tokens), 0).label("output_tokens"),
        func.avg(UsageRecordDb.tokens_per_second).label("average_tps"),
    ).outerjoin(UsageRecordDb, join_on)
    if rng.user_id is not None:
        query = query.filter(UserDb.id == rng.user_id)
    rows = query.group_by(UserDb.id, UserDb.name).order_by(_tokens_sum().desc()).all()

    users = [
        UserUsage(
            user_id=row.user_id,
            user_name=row.user_name,
            requests=int(row.requests or 0),
            tokens=int(row.tokens or 0),
            input_tokens=int(row.input_tokens or 0),
            output_tokens=int(row.output_tokens or 0),
            last_used_at=row.last_used_at,
        )
        for row in rows
    ]
    return ByUserResponse(users=users)


@router.get(
    "/distributions",
    response_model=DistributionResponse,
    responses={
        200: {"description": "Token distribution retrieved successfully"},
        401: {"description": "Admin authentication required"},
    },
)
def distributions(
    rng: TimeRange = Depends(TimeRange.get_request),  # noqa: B008
    _: str = Depends(security.require_admin),  # noqa: B008
    db: Session = Depends(get_db),  # noqa: B008
) -> DistributionResponse:
    """Percentile breakdown (min, P25, P50, P75, P90, P95, max) of per-request input and output tokens over the range."""
    clauses = _scope_clauses(rng.start, rng.end, rng.user_id, rng.model)

    row = (
        db.query(
            func.count(UsageRecordDb.id).label("total"),
            func.coalesce(func.min(UsageRecordDb.input_tokens), 0),
            func.coalesce(func.percentile_cont(0.25).within_group(UsageRecordDb.input_tokens), 0),
            func.coalesce(func.percentile_cont(0.50).within_group(UsageRecordDb.input_tokens), 0),
            func.coalesce(func.percentile_cont(0.75).within_group(UsageRecordDb.input_tokens), 0),
            func.coalesce(func.percentile_cont(0.90).within_group(UsageRecordDb.input_tokens), 0),
            func.coalesce(func.percentile_cont(0.95).within_group(UsageRecordDb.input_tokens), 0),
            func.coalesce(func.max(UsageRecordDb.input_tokens), 0),
            func.coalesce(func.min(UsageRecordDb.output_tokens), 0),
            func.coalesce(func.percentile_cont(0.25).within_group(UsageRecordDb.output_tokens), 0),
            func.coalesce(func.percentile_cont(0.50).within_group(UsageRecordDb.output_tokens), 0),
            func.coalesce(func.percentile_cont(0.75).within_group(UsageRecordDb.output_tokens), 0),
            func.coalesce(func.percentile_cont(0.90).within_group(UsageRecordDb.output_tokens), 0),
            func.coalesce(func.percentile_cont(0.95).within_group(UsageRecordDb.output_tokens), 0),
            func.coalesce(func.max(UsageRecordDb.output_tokens), 0),
        )
        .filter(*clauses)
        .one()
    )

    total = int(row[0])
    zero = PercentileBreakdown(min=0, p25=0, p50=0, p75=0, p90=0, p95=0, max=0)
    if total == 0:
        return DistributionResponse(input_tokens=zero, output_tokens=zero, total_requests=0)

    return DistributionResponse(
        input_tokens=PercentileBreakdown(
            min=int(row[1]),
            p25=int(row[2]),
            p50=int(row[3]),
            p75=int(row[4]),
            p90=int(row[5]),
            p95=int(row[6]),
            max=int(row[7]),
        ),
        output_tokens=PercentileBreakdown(
            min=int(row[8]),
            p25=int(row[9]),
            p50=int(row[10]),
            p75=int(row[11]),
            p90=int(row[12]),
            p95=int(row[13]),
            max=int(row[14]),
        ),
        total_requests=total,
    )


@router.get(
    "/model-mix",
    response_model=ModelMixResponse,
    response_model_exclude_none=True,
    responses={
        200: {"description": "Per-user model breakdown retrieved successfully"},
        401: {"description": "Admin authentication required"},
    },
)
def model_mix(
    rng: TimeRange = Depends(TimeRange.get_request),  # noqa: B008
    _: str = Depends(security.require_admin),  # noqa: B008
    db: Session = Depends(get_db),  # noqa: B008
) -> ModelMixResponse:
    """Per-user model breakdown (requests, input/output tokens) over the range, busiest model first per user."""
    routed_model = _routed_model_expr()
    scope = _scope_clauses(rng.start, rng.end, rng.user_id)
    if rng.model:
        scope.append(routed_model == rng.model.strip())
    join_on = and_(UsageRecordDb.user_id == UserDb.id, *scope)
    query = db.query(
        UserDb.id.label("user_id"),
        UserDb.name.label("user_name"),
        routed_model.label("model"),
        func.count(UsageRecordDb.id).label("requests"),
        func.coalesce(func.sum(UsageRecordDb.input_tokens), 0).label("input_tokens"),
        func.coalesce(func.sum(UsageRecordDb.output_tokens), 0).label("output_tokens"),
        func.avg(UsageRecordDb.tokens_per_second).label("average_tps"),
    ).outerjoin(UsageRecordDb, join_on)
    if rng.user_id is not None:
        query = query.filter(UserDb.id == rng.user_id)
    rows = query.group_by(UserDb.id, UserDb.name, routed_model).order_by(UserDb.name, func.count(UsageRecordDb.id).desc()).all()

    users_map: dict = {}
    for row in rows:
        uid = str(row.user_id)
        if uid not in users_map:
            users_map[uid] = UserModelMix(
                user_id=row.user_id,
                user_name=row.user_name,
                total_requests=0,
                models=[],
            )
        reqs = int(row.requests or 0)
        if row.model is not None and reqs > 0:
            users_map[uid].total_requests += reqs
            users_map[uid].models.append(
                ModelSlice(
                    model=row.model,
                    requests=reqs,
                    input_tokens=int(row.input_tokens or 0),
                    output_tokens=int(row.output_tokens or 0),
                    average_tps=round(float(getattr(row, "average_tps", None)), 2) if getattr(row, "average_tps", None) is not None else None,
                )
            )

    users = sorted(users_map.values(), key=lambda u: u.total_requests, reverse=True)
    return ModelMixResponse(users=users)


@router.get(
    "/thinking-level-mix",
    response_model=ThinkingLevelMixResponse,
    responses={
        200: {"description": "Per-user thinking-level breakdown retrieved successfully"},
        401: {"description": "Admin authentication required"},
    },
)
def thinking_level_mix(
    rng: TimeRange = Depends(TimeRange.get_request),  # noqa: B008
    _: str = Depends(security.require_admin),  # noqa: B008
    db: Session = Depends(get_db),  # noqa: B008
) -> ThinkingLevelMixResponse:
    """Per-user thinking-level breakdown (request and token totals) over the selected range.

    A null thinking level is retained as its own bucket so the totals include older requests and
    clients that did not report an effort level.
    """
    normalized_level = func.nullif(func.lower(func.trim(UsageRecordDb.reasoning_level)), "")
    rows = (
        db.query(
            UserDb.id.label("user_id"),
            UserDb.name.label("user_name"),
            normalized_level.label("thinking_level"),
            func.count(UsageRecordDb.id).label("requests"),
            func.coalesce(func.sum(UsageRecordDb.input_tokens), 0).label("input_tokens"),
            func.coalesce(func.sum(UsageRecordDb.output_tokens), 0).label("output_tokens"),
        )
        .join(UserDb, UsageRecordDb.user_id == UserDb.id)
        .filter(*_scope_clauses(rng.start, rng.end, rng.user_id, rng.model))
        .group_by(UserDb.id, UserDb.name, normalized_level)
        .order_by(UserDb.name, func.count(UsageRecordDb.id).desc(), normalized_level)
        .all()
    )

    users_map: Dict[str, UserThinkingLevelMix] = {}
    for row in rows:
        uid = str(row.user_id)
        if uid not in users_map:
            users_map[uid] = UserThinkingLevelMix(
                user_id=row.user_id,
                user_name=row.user_name,
                total_requests=0,
                thinking_levels=[],
            )
        reqs = int(row.requests or 0)
        users_map[uid].total_requests += reqs
        users_map[uid].thinking_levels.append(
            ThinkingLevelSlice(
                thinking_level=row.thinking_level,
                requests=reqs,
                input_tokens=int(row.input_tokens or 0),
                output_tokens=int(row.output_tokens or 0),
            )
        )

    users = sorted(
        users_map.values(),
        key=lambda user: (-user.total_requests, (user.user_name or "").lower()),
    )
    return ThinkingLevelMixResponse(users=users)


# Bound analytics concurrency per worker. Each read gets its own SQLAlchemy
# session; inference credentials, routing state, and write paths are untouched.
_dashboard_reads = ThreadPoolExecutor(max_workers=4, thread_name_prefix="dashboard-read")


def _dashboard_read(compute, rng, principal):
    from app.utils.postgres.base import SessionFactory

    with SessionFactory() as session:
        return compute(rng=rng, _=principal, db=session)


@router.get("/dashboard")
def dashboard_analytics(
    rng: TimeRange = Depends(TimeRange.get_request),
    _: str = Depends(security.require_admin),
) -> dict:
    """One round trip with bounded, independent, read-only analytics work."""
    from app.routes.lookups import analytics_lookups

    computations = {
        "overview": overview,
        "activity": activity,
        "hourly": hourly,
        "lookups": analytics_lookups,
        "model_mix": model_mix,
        "thinking_level_mix": thinking_level_mix,
    }
    futures = {name: _dashboard_reads.submit(_dashboard_read, compute, rng, _) for name, compute in computations.items()}
    result = {}
    for name, future in futures.items():
        try:
            result[name] = future.result()
        except Exception:
            if name in {"overview", "activity", "hourly", "lookups"}:
                raise
            # Preserve the prior optional-panel behavior.
            logger.exception("Optional dashboard analytics unavailable: %s", name)
            result[name] = None
    return result
