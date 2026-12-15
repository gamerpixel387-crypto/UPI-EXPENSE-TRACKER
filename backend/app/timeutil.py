"""Time helpers.

Timestamps are stored as naive UTC. Budget periods (today / this week / this
month) are defined in India Standard Time, because "today" for the user ends
at IST midnight, not UTC midnight.
"""

from datetime import date, datetime, time, timedelta, timezone

IST = timezone(timedelta(hours=5, minutes=30), "IST")


def utcnow() -> datetime:
    return datetime.now(timezone.utc).replace(tzinfo=None)


def to_naive_utc(dt: datetime) -> datetime:
    if dt.tzinfo is None:
        return dt
    return dt.astimezone(timezone.utc).replace(tzinfo=None)


def to_ist(naive_utc: datetime) -> datetime:
    return naive_utc.replace(tzinfo=timezone.utc).astimezone(IST)


def _ist_midnight_utc(d: date) -> datetime:
    return to_naive_utc(datetime.combine(d, time.min, tzinfo=IST))


def period_bounds(period: str, now_utc: datetime | None = None) -> tuple[datetime, datetime]:
    """Return [start, end) in naive UTC for an IST-based period.

    period: today | this_week (Mon-Sun) | this_month | last_month | last_7_days | last_30_days
    """
    now_utc = now_utc or utcnow()
    today = to_ist(now_utc).date()

    if period == "today":
        start = today
        end = today + timedelta(days=1)
    elif period == "this_week":
        start = today - timedelta(days=today.weekday())
        end = start + timedelta(days=7)
    elif period == "this_month":
        start = today.replace(day=1)
        end = (start + timedelta(days=32)).replace(day=1)
    elif period == "last_month":
        end = today.replace(day=1)
        start = (end - timedelta(days=1)).replace(day=1)
    elif period == "last_7_days":
        return now_utc - timedelta(days=7), now_utc
    elif period == "last_30_days":
        return now_utc - timedelta(days=30), now_utc
    else:
        raise ValueError(f"unknown period: {period}")

    return _ist_midnight_utc(start), _ist_midnight_utc(end)


BUDGET_PERIOD_TO_RANGE = {"DAILY": "today", "WEEKLY": "this_week", "MONTHLY": "this_month"}
