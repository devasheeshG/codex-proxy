"""Read-only, independently scoped credentials for personal widgets."""

from datetime import datetime, timedelta, timezone

import jwt
from fastapi import APIRouter, Depends, Header, HTTPException, Response
from fastapi.responses import PlainTextResponse
from sqlalchemy.orm import Session

from app.config import get_settings
from app.utils import rotation, security
from app.utils.models.api import AccountStatus, ProviderHealth
from app.utils.pool_quota import pool_quota_metrics
from app.utils.postgres import AccountDb, get_db

router = APIRouter(prefix="/widgets", tags=["Widgets"])


@router.post("/token")
def create_token(_: str = Depends(security.require_admin)):
    settings = get_settings()
    expires = datetime.now(timezone.utc) + timedelta(days=30)
    token = jwt.encode({"aud": "widget", "role": "widget", "exp": expires}, settings.JWT_SECRET, algorithm=settings.JWT_ALGORITHM)
    return {"token": token, "expires_at": expires}


@router.get("/snapshot")
def snapshot(response: Response, authorization: str = Header(default=""), db: Session = Depends(get_db)):
    settings = get_settings()
    try:
        scheme, token = authorization.split(" ", 1)
        if scheme.lower() != "bearer":
            raise ValueError("Invalid scheme")
        claims = jwt.decode(
            token, settings.JWT_SECRET, algorithms=[settings.JWT_ALGORITHM], audience="widget", options={"require": ["exp", "aud", "role"]}
        )
        if claims["role"] != "widget":
            raise ValueError("Invalid scope")
    except (ValueError, jwt.PyJWTError):
        raise HTTPException(status_code=401, detail="Invalid or expired widget token") from None
    now = datetime.now(timezone.utc)
    accounts = db.query(AccountDb).order_by(AccountDb.priority.asc(), AccountDb.created_at.asc()).all()
    response.headers["Cache-Control"] = "no-store"
    return {
        "generated_at": now,
        "total_accounts": len(accounts),
        "available_accounts": sum(rotation.is_usable(a, now) for a in accounts),
        "authenticated_accounts": sum(bool(a.authenticated_override) or a.provider_health != ProviderHealth.REAUTH_REQUIRED for a in accounts),
        "accounts": [
            {
                "id": str(a.id),
                "label": f"Account {i + 1}",
                "available": rotation.is_usable(a, now),
                "included_in_average": a.status != AccountStatus.DISABLED
                and (bool(a.authenticated_override) or a.provider_health != ProviderHealth.REAUTH_REQUIRED),
                "reset_credits": max(0, getattr(a, "reset_credits_available", 0) or 0),
                "five_hour_used_pct": a.five_hour_used_pct,
                "five_hour_reset_at": a.five_hour_reset_at,
                "weekly_used_pct": a.weekly_used_pct,
                "weekly_reset_at": a.weekly_reset_at,
                "updated_at": a.quota_refreshed_at,
            }
            for i, a in enumerate(accounts)
        ],
    }


@router.get("/summary")
def summary(data: dict = Depends(snapshot), db: Session = Depends(get_db)):
    """Compact live data without exposing account IDs or the full account list."""
    account = next((a for a in data["accounts"] if a["available"]), next(iter(data["accounts"]), None))
    quota = pool_quota_metrics(db.query(AccountDb).all(), data["generated_at"])
    pooled = {
        "five_hour_used_pct": quota["five_hour_average_pct"] / 100.0,
        "weekly_used_pct": quota["weekly_average_pct"] / 100.0,
        "five_hour_reset_at": quota["five_hour_reset_at"],
        "weekly_reset_at": quota["weekly_reset_at"],
    }
    return {key: value for key, value in data.items() if key != "accounts"} | {
        # Keep the old account shape for installed scripts until users replace them.
        "account": {"label": "Pool usage", "available": bool(data["available_accounts"]), "updated_at": data["generated_at"], **pooled}
        if account
        else None,
        "five_hour_used_pct": quota["five_hour_average_pct"] / 100.0,
        "weekly_used_pct": quota["weekly_average_pct"] / 100.0,
        "five_hour_reset_at": quota["five_hour_reset_at"],
        "weekly_reset_at": quota["weekly_reset_at"],
        "reset_credits_available": quota["reset_credits_available"],
    }


@router.get("/rainmeter", response_class=PlainTextResponse)
def rainmeter(data: dict = Depends(summary), layout: str = "legacy"):
    """Line-based snapshot for Rainmeter's WebParser (no JSON parser needed)."""

    def percent(value):
        return "Unknown" if value is None else str(round(value * 100, 1)) + "%"

    reset = data["five_hour_reset_at"]
    epoch = int(reset.replace(tzinfo=timezone.utc).timestamp()) if reset else 0
    lines = [
        percent(data["five_hour_used_pct"]),
        percent(data["weekly_used_pct"]),
        str(epoch),
        str(data["available_accounts"]),
        str(data["authenticated_accounts"]),
        str(data["total_accounts"]),
        data["generated_at"].isoformat(),
    ]
    if layout == "wide":
        weekly = data["weekly_reset_at"]
        lines += [str(int(weekly.timestamp())) if weekly else "0", str(data["reset_credits_available"])]
    return PlainTextResponse("\n".join(lines), headers={"Cache-Control": "no-store"})
