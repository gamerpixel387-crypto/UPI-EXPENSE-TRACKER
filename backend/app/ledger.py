"""Read-side ledger queries. All totals are computed in SQL, never by the LLM."""

from __future__ import annotations

from datetime import date, datetime, timedelta
from decimal import Decimal
from typing import Any

from sqlalchemy import func, or_, select
from sqlalchemy.orm import Session

from app.budgets import spent_against_budget
from app.finance.calculators import add_months, loan_monthly_interest
from app.models import Budget, LoanOrDue, Transaction
from app.timeutil import period_bounds, to_ist, utcnow

TIMEFRAMES = ("today", "this_week", "this_month", "last_month", "last_7_days", "last_30_days")
_TIMEFRAME_TO_BUDGET = {"today": "DAILY", "this_week": "WEEKLY", "this_month": "MONTHLY"}


def _money(v: Decimal | float | int | None) -> float:
    return float(Decimal(str(v or 0)).quantize(Decimal("0.01")))


def _debits(user_id: int, start: datetime, end: datetime, category: str | None,
            merchants: list[str] | None):
    conds = [
        Transaction.user_id == user_id,
        Transaction.type == "DEBIT",
        Transaction.timestamp >= start,
        Transaction.timestamp < end,
    ]
    if category:
        conds.append(Transaction.category == category)
    if merchants:
        terms = []
        for m in merchants:
            like = f"%{m.strip().lower()}%"
            terms.append(func.lower(func.coalesce(Transaction.merchant_name, "")).like(like))
            terms.append(func.lower(func.coalesce(Transaction.upi_vpa, "")).like(like))
        conds.append(or_(*terms))
    return conds


def get_spending_summary(
    db: Session,
    user_id: int,
    timeframe: str,
    category: str | None = None,
    merchants: list[str] | None = None,
    now: datetime | None = None,
) -> dict[str, Any]:
    if timeframe not in TIMEFRAMES:
        raise ValueError(f"timeframe must be one of {TIMEFRAMES}")
    now = now or utcnow()
    start, end = period_bounds(timeframe, now)
    conds = _debits(user_id, start, end, category, merchants)

    total, count = db.execute(
        select(func.coalesce(func.sum(Transaction.amount), 0), func.count(Transaction.id))
        .where(*conds)
    ).one()

    merchant_key = func.coalesce(Transaction.merchant_name, Transaction.upi_vpa, "Unknown")
    top = db.execute(
        select(merchant_key, func.sum(Transaction.amount), func.count(Transaction.id))
        .where(*conds)
        .group_by(merchant_key)
        .order_by(func.sum(Transaction.amount).desc())
        .limit(5)
    ).all()

    by_cat = db.execute(
        select(Transaction.category, func.sum(Transaction.amount))
        .where(*conds)
        .group_by(Transaction.category)
        .order_by(func.sum(Transaction.amount).desc())
    ).all()

    result: dict[str, Any] = {
        "timeframe": timeframe,
        "category": category,
        "merchants_filter": merchants or None,
        "from": to_ist(start).date().isoformat(),
        "to": to_ist(min(end - timedelta(microseconds=1), now)).date().isoformat(),
        "total_spent": _money(total),
        "transaction_count": int(count),
        "top_merchants": [
            {"merchant": m, "total": _money(t), "count": int(c)} for m, t, c in top
        ],
        "by_category": [{"category": c, "total": _money(t)} for c, t in by_cat],
        "budget": None,
    }

    period = _TIMEFRAME_TO_BUDGET.get(timeframe)
    if period and not merchants:
        budget = db.scalar(
            select(Budget).where(
                Budget.user_id == user_id,
                Budget.period == period,
                Budget.category.is_(None) if category is None else Budget.category == category,
            )
        )
        if budget:
            limit = Decimal(budget.limit_amount)
            spent = spent_against_budget(db, user_id, period, category, now)
            result["budget"] = {
                "spent_against_limit": _money(spent),
                "period": period,
                "limit": _money(limit),
                "remaining": _money(max(limit - spent, Decimal(0))),
                "over_by": _money(max(spent - limit, Decimal(0))),
                "pct_used": float((spent / limit * 100).quantize(Decimal("0.1"))),
            }
    return result


def _next_due(today: date, due_day: int) -> date:
    """Next date on/after today with this due day, clamped to short months (31 -> 30/28)."""
    anchor = date(2000, 1, due_day)  # January has 31 days, so any 1-31 is valid
    months_from_anchor = (today.year - 2000) * 12 + today.month - 1
    candidate = add_months(anchor, months_from_anchor)
    if candidate < today:
        candidate = add_months(anchor, months_from_anchor + 1)
    return candidate


def get_upcoming_dues(db: Session, user_id: int, now: datetime | None = None,
                      days_ahead: int = 31) -> dict[str, Any]:
    today = to_ist(now or utcnow()).date()
    loans = db.scalars(select(LoanOrDue).where(LoanOrDue.user_id == user_id)).all()

    items = []
    total_emi = Decimal(0)
    total_interest = Decimal(0)
    for loan in loans:
        due = _next_due(today, loan.due_day_of_month)
        interest = Decimal(str(loan_monthly_interest(loan.principal_remaining, loan.interest_rate_pa)))
        total_emi += Decimal(loan.emi_amount)
        total_interest += interest
        if (due - today).days <= days_ahead:
            items.append({
                "name": loan.name,
                "type": loan.loan_type,
                "amount": _money(loan.emi_amount),
                "due_date": due.isoformat(),
                "days_until_due": (due - today).days,
                "principal_remaining": _money(loan.principal_remaining),
                "interest_rate_pa": float(loan.interest_rate_pa),
                "interest_this_month": _money(interest),
            })
    items.sort(key=lambda i: i["due_date"])
    return {
        "as_of": today.isoformat(),
        "dues": items,
        "total_monthly_emi": _money(total_emi),
        "total_monthly_interest": _money(total_interest),
        "loan_count": len(loans),
    }


def recent_debits(db: Session, user_id: int, days: int, now: datetime | None = None):
    now = now or utcnow()
    return db.scalars(
        select(Transaction).where(
            Transaction.user_id == user_id,
            Transaction.type == "DEBIT",
            Transaction.timestamp >= now - timedelta(days=days),
            Transaction.timestamp <= now,
        )
    ).all()
