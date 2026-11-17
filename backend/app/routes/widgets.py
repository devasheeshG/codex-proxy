"""Read-only, independently scoped credentials for personal widgets."""

from datetime import datetime, timedelta, timezone

import jwt
from fastapi import APIRouter, Depends, Header, HTTPException, Response
from sqlalchemy.orm import Session

from app.config import get_settings
from app.utils import rotation, security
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
