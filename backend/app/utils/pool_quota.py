"""Shared dashboard and widget pool quota semantics."""

from datetime import datetime, timezone

from app.utils import rotation
from app.utils.models.api import AccountStatus, ProviderHealth


def pool_quota_metrics(accounts, now):
    # Dashboard inventory counts every enabled account with valid authentication,
    # including accounts in a temporary cooldown. Immediate routing eligibility is
    # reported separately through usable_accounts.
    active_accounts = [
        account for account in accounts if account.status != AccountStatus.DISABLED and account.provider_health != ProviderHealth.REAUTH_REQUIRED
    ]
    usable_accounts = [account for account in accounts if rotation.is_usable(account, now)]

    def authenticated(account) -> bool:
        expiry = account.expires_at
        if expiry.tzinfo is None:
            expiry = expiry.replace(tzinfo=timezone.utc)
        return account.status != AccountStatus.DISABLED and account.provider_health != ProviderHealth.REAUTH_REQUIRED and expiry > now

    authenticated_accounts = sum(authenticated(account) for account in accounts)

    def average_window_pct(field: str) -> float:
        values = [getattr(account, field) for account in active_accounts if getattr(account, field) is not None]
        return round(sum(values) / len(values) * 100.0, 2) if values else 0.0

    def earliest_reset_at(field: str) -> datetime | None:
        """Only advertise resets that replenish quota the account can use.

        A different exhausted window (or a cooldown) can keep an account
        blocked after this reset. Include it only if those blockers expire by
        the reset time, including simultaneous resets.
        """
        key = {"five_hour_reset_at": "five_hour", "session_reset_at": "five_hour", "weekly_reset_at": "weekly", "monthly_reset_at": "monthly"}[field]

        def utc(value: datetime | None) -> datetime | None:
            return value.replace(tzinfo=timezone.utc) if value is not None and value.tzinfo is None else value

        resets = []
        for account in active_accounts:
            windows = rotation.quota_windows(account)
            target = next(window for window in windows if window.key == key)
            reset_at = utc(target.reset_at)
            if reset_at is None or reset_at <= now or not target.used_pct or target.used_pct <= 0:
                continue
            cooldown = utc(account.cooldown_until)
            if cooldown is not None and cooldown > reset_at:
                continue
            blocked = any(
                window.key != key
                and window.used_pct is not None
                and window.used_pct >= window.threshold
                and (utc(window.reset_at) is None or utc(window.reset_at) > reset_at)
                for window in windows
            )
            if not blocked:
                resets.append(reset_at)
        return min(resets, default=None)

    # A weekly-exhausted account has no usable five-hour capacity even when
    # the provider's cached five-hour field is stale or lower. Count it as
    # fully used so the pool average reflects the capacity users can actually
    # consume.
    five_hour_values = []
    for account in active_accounts:
        if account.weekly_used_pct is not None and account.weekly_used_pct >= 1.0:
            five_hour_values.append(1.0)
            continue
        value = getattr(account, "five_hour_used_pct", None)
        if value is not None:
            five_hour_values.append(value)
    five_hour_average_pct = round(sum(five_hour_values) / len(five_hour_values) * 100.0, 2) if five_hour_values else 0.0
    weekly_average_pct = average_window_pct("weekly_used_pct")
    monthly_average_pct = average_window_pct("monthly_used_pct")
    five_hour_reset_at = earliest_reset_at("five_hour_reset_at")
    weekly_reset_at = earliest_reset_at("weekly_reset_at")
    monthly_reset_at = earliest_reset_at("monthly_reset_at")
    if active_accounts:
        pool_used_pct = round(
            sum(max(0.0, min(1.0, rotation.account_load(account))) for account in active_accounts) / len(active_accounts),
            6,
        )
        pool_remaining_pct = round(1.0 - pool_used_pct, 6)
    else:
        pool_used_pct = 0.0
        pool_remaining_pct = 0.0

    return {
        "authenticated_accounts": authenticated_accounts,
        "active_accounts": active_accounts,
        "usable_accounts": usable_accounts,
        "five_hour_average_pct": five_hour_average_pct,
        "weekly_average_pct": weekly_average_pct,
        "monthly_average_pct": monthly_average_pct,
        "five_hour_reset_at": five_hour_reset_at,
        "weekly_reset_at": weekly_reset_at,
        "monthly_reset_at": monthly_reset_at,
        "pool_used_pct": pool_used_pct,
        "pool_remaining_pct": pool_remaining_pct,
        "reset_credits_available": sum(max(0, getattr(a, "reset_credits_available", 0) or 0) for a in active_accounts),
    }
