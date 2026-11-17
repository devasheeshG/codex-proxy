"""Read-only, independently scoped credentials for personal widgets."""

from datetime import datetime, timedelta, timezone

import jwt
from fastapi import APIRouter, Depends, Header, HTTPException, Response
from fastapi.responses import PlainTextResponse
from sqlalchemy.orm import Session

from app.config import get_settings
from app.utils import rotation, security
from app.utils.models.api import ProviderHealth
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
def summary(data: dict = Depends(snapshot)):
    """Compact live data without exposing account IDs or the full account list."""
    account = next((a for a in data["accounts"] if a["available"]), next(iter(data["accounts"]), None))
    return {key: value for key, value in data.items() if key != "accounts"} | {
        "account": {key: value for key, value in account.items() if key != "id"} if account else None
    }


@router.get("/rainmeter", response_class=PlainTextResponse)
def rainmeter(data: dict = Depends(summary)):
    """Line-based snapshot for Rainmeter's WebParser (no JSON parser needed)."""
    account = data["account"] or {}

    def percent(value):
        return "Unknown" if value is None else str(round(value * 100)) + "%"

    reset = account.get("five_hour_reset_at")
    epoch = int(reset.replace(tzinfo=timezone.utc).timestamp()) if reset else 0
    lines = [
        percent(account.get("five_hour_used_pct")),
        percent(account.get("weekly_used_pct")),
        str(epoch),
        str(data["available_accounts"]),
        str(data["authenticated_accounts"]),
        str(data["total_accounts"]),
        data["generated_at"].isoformat(),
    ]
    return PlainTextResponse("\n".join(lines), headers={"Cache-Control": "no-store"})
