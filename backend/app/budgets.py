"""Multi-tier spend limits and the cooling-off nudge decision.

The phone needs an answer in milliseconds when a UPI app opens, so the status
is cached (Redis if configured, else in-process) and invalidated on every
ledger write. The phone also keeps its own last-known copy so the nudge works
offline; see mobile/src/nudge.
"""

from __future__ import annotations

import json
import time
from datetime import datetime
from decimal import Decimal
from typing import Any, Protocol

from sqlalchemy import func, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.config import get_settings
from app.models import Budget, Transaction
from app.timeutil import BUDGET_PERIOD_TO_RANGE, period_bounds, to_ist, utcnow

CACHE_TTL_SECONDS = 60


class StatusCache(Protocol):
    def get(self, key: str) -> dict | None: ...
    def set(self, key: str, value: dict) -> None: ...
    def invalidate_user(self, user_id: int) -> None: ...


class MemoryCache:
    def __init__(self) -> None:
        self._data: dict[str, tuple[float, dict]] = {}

    def get(self, key: str) -> dict | None:
        hit = self._data.get(key)
        if not hit or hit[0] < time.monotonic():
            return None
        return hit[1]

    def set(self, key: str, value: dict) -> None:
        self._data[key] = (time.monotonic() + CACHE_TTL_SECONDS, value)

    def invalidate_user(self, user_id: int) -> None:
        prefix = f"budget:{user_id}:"
        for k in [k for k in self._data if k.startswith(prefix)]:
            del self._data[k]


class RedisCache:  # pragma: no cover - exercised against a real Redis in staging
    def __init__(self, url: str) -> None:
        import redis

        self._r = redis.Redis.from_url(url, decode_responses=True)

    def get(self, key: str) -> dict | None:
        raw = self._r.get(key)
        return json.loads(raw) if raw else None

    def set(self, key: str, value: dict) -> None:
        self._r.set(key, json.dumps(value), ex=CACHE_TTL_SECONDS)

    def invalidate_user(self, user_id: int) -> None:
        for k in self._r.scan_iter(f"budget:{user_id}:*"):
            self._r.delete(k)


_cache: StatusCache | None = None


def get_cache() -> StatusCache:
    global _cache
    if _cache is None:
        url = get_settings().redis_url
        _cache = RedisCache(url) if url else MemoryCache()
    return _cache


def spent_against_budget(db: Session, user_id: int, period: str, category: str | None, now: datetime) -> Decimal:
    start, end = period_bounds(BUDGET_PERIOD_TO_RANGE[period], now)
    q = select(func.coalesce(func.sum(Transaction.amount), 0)).where(
        Transaction.user_id == user_id,
        Transaction.type == "DEBIT",
        Transaction.category != "Transfers" if category is None else Transaction.category == category,
        Transaction.timestamp >= start,
        Transaction.timestamp < end,
    )
    return Decimal(str(db.scalar(q)))


def compute_status(db: Session, user_id: int, now: datetime | None = None) -> dict[str, Any]:
    """Spend vs every limit the user has set. Transfers to people are excluded
    from overall limits: paying rent to a flatmate is not discretionary spend."""
    now = now or utcnow()
    budgets = db.scalars(select(Budget).where(Budget.user_id == user_id)).all()
    rows = []
    for b in budgets:
        spent = spent_against_budget(db, user_id, b.period, b.category, now)
        limit = Decimal(b.limit_amount)
        pct = (spent / limit * 100).quantize(Decimal("0.1"))
        rows.append({
            "budget_id": b.id,
            "period": b.period,
            "category": b.category,
            "limit": float(limit),
            "spent": float(spent.quantize(Decimal("0.01"))),
            "remaining": float(max(limit - spent, Decimal(0)).quantize(Decimal("0.01"))),
            "pct_used": float(pct),
            "alert_threshold_pct": b.alert_threshold_pct,
            "threshold_crossed": pct >= b.alert_threshold_pct,
            "exceeded": spent > limit,
        })
    rows.sort(key=lambda r: ({"DAILY": 0, "WEEKLY": 1, "MONTHLY": 2}[r["period"]], r["category"] or ""))

    daily = next((r for r in rows if r["period"] == "DAILY" and r["category"] is None), None)
    nudge = {"should_nudge": False, "remaining_today": None, "message": None}
    if daily:
        nudge["remaining_today"] = daily["remaining"]
        if daily["threshold_crossed"]:
            nudge["should_nudge"] = True
            if daily["exceeded"]:
                over = round(daily["spent"] - daily["limit"], 2)
                nudge["message"] = f"You are Rs {over:,.2f} over today's budget."
            else:
                nudge["message"] = f"Only Rs {daily['remaining']:,.2f} left in today's budget."

    return {
        "as_of": now.isoformat() + "Z",
        "ist_date": to_ist(now).date().isoformat(),
        "budgets": rows,
        "nudge": nudge,
    }


def get_status(db: Session, user_id: int, now: datetime | None = None) -> dict[str, Any]:
    now = now or utcnow()
    key = f"budget:{user_id}:{to_ist(now).date().isoformat()}"
    cache = get_cache()
    cached = cache.get(key)
    if cached is not None:
        return cached
    status = compute_status(db, user_id, now)
    cache.set(key, status)
    return status


def upsert_budget(db: Session, user_id: int, period: str, limit_amount: Decimal,
                  category: str | None, alert_threshold_pct: int) -> Budget:
    find = select(Budget).where(
        Budget.user_id == user_id,
        Budget.period == period,
        Budget.category.is_(None) if category is None else Budget.category == category,
    )
    for attempt in range(2):
        budget = db.scalar(find)
        if budget is None:
            budget = Budget(user_id=user_id, period=period, category=category)
            db.add(budget)
        budget.limit_amount = limit_amount
        budget.alert_threshold_pct = alert_threshold_pct
        try:
            db.commit()
            break
        except IntegrityError:
            # A simultaneous request (a double tap) created the same limit first: update that one.
            db.rollback()
            if attempt == 1:
                raise
    get_cache().invalidate_user(user_id)
    return budget
