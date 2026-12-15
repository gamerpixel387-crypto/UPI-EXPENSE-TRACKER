"""Onboarding leak audit (Module A) and habit substitution (Module C).

Both are deterministic: they group ledger rows and call the calculators. No
LLM is involved, so the 'Aha!' numbers on first launch are always exact.
"""

from __future__ import annotations

from collections import defaultdict
from dataclasses import dataclass, field
from datetime import datetime
from decimal import Decimal
from typing import Any

from sqlalchemy.orm import Session

from app.finance.calculators import habit_opportunity_cost
from app.ledger import recent_debits
from app.models import Transaction
from app.timeutil import to_ist, utcnow

DISCRETIONARY = {"Food & Dining", "Shopping/Impulse", "Commute/Fuel", "Groceries"}
LATE_NIGHT_HOURS = {22, 23, 0, 1, 2, 3}  # IST

ALTERNATIVES: dict[str, list[str]] = {
    "Food & Dining": [
        "Batch-cook two weekday dinners on Sunday",
        "Keep a 'delivery day' once a week instead of on demand",
        "If you order often, compare the app's paid membership against delivery fees",
    ],
    "Commute/Fuel": [
        "Check a monthly metro or city bus pass for regular routes",
        "Pool office rides with colleagues on fixed days",
        "Book rides in advance for peak hours to avoid surge pricing",
    ],
    "Shopping/Impulse": [
        "Use a 48-hour wishlist rule before checking out",
        "Unsubscribe from sale notifications for the top apps you buy from",
    ],
    "Groceries": [
        "Plan a weekly list and do one larger order instead of many small top-ups",
        "Compare per-unit prices against a monthly local kirana order",
    ],
}


def _merchant_key(t: Transaction) -> str | None:
    """None when the payee is unknown: such rows are unrelated to each other, so
    they must never be grouped into one 'merchant'."""
    return (t.merchant_name or t.upi_vpa or "").strip() or None


@dataclass
class _Group:
    label: str
    category: str
    kind: str
    total: Decimal = Decimal(0)
    count: int = 0
    txns: list[Transaction] = field(default_factory=list)

    def add(self, t: Transaction) -> None:
        self.total += Decimal(t.amount)
        self.count += 1
        self.txns.append(t)


def leak_audit(db: Session, user_id: int, now: datetime | None = None,
               days: int = 30, top_n: int = 3, min_count: int = 3) -> dict[str, Any]:
    """Top recurring discretionary 'micro-spend leaks' in the last ``days`` days."""
    now = now or utcnow()
    debits = [t for t in recent_debits(db, user_id, days, now) if t.category in DISCRETIONARY]

    by_merchant: dict[str, _Group] = {}
    late_night_food = _Group("Late-night food orders", "Food & Dining", "late_night")
    for t in debits:
        key = _merchant_key(t)
        if key:
            by_merchant.setdefault(
                key.lower(), _Group(key, t.category, "merchant")
            ).add(t)
        if t.category == "Food & Dining" and to_ist(t.timestamp).hour in LATE_NIGHT_HOURS:
            late_night_food.add(t)

    candidates = [g for g in by_merchant.values() if g.count >= min_count]
    if late_night_food.count >= min_count:
        candidates.append(late_night_food)
    candidates.sort(key=lambda g: (-g.total, -g.count, g.label.lower()))

    leaks = []
    for g in candidates[:top_n]:
        total = float(g.total.quantize(Decimal("0.01")))
        unit = "orders" if g.category == "Food & Dining" else "payments"
        if g.kind == "late_night":
            headline = f"You spent Rs {total:,.0f} on late-night food across {g.count} orders"
        else:
            headline = f"You spent Rs {total:,.0f} at {g.label} across {g.count} {unit}"
        leaks.append({
            "kind": g.kind,
            "label": g.label,
            "category": g.category,
            "total": total,
            "count": g.count,
            "avg_ticket": float((g.total / g.count).quantize(Decimal("0.01"))),
            "headline": headline + f" in the last {days} days.",
        })

    total_discretionary = sum((Decimal(t.amount) for t in debits), Decimal(0))
    return {
        "window_days": days,
        "discretionary_spend": float(total_discretionary.quantize(Decimal("0.01"))),
        "transactions_scanned": len(debits),
        "leaks": leaks,
    }


def habit_suggestions(db: Session, user_id: int, now: datetime | None = None,
                      weeks: int = 4, min_per_week: float = 4.0, cuts_per_week: int = 3,
                      years: int = 3, rate_pct: float = 12) -> dict[str, Any]:
    """Merchants used ``min_per_week``+ times a week, with the value of cutting some."""
    now = now or utcnow()
    debits = [t for t in recent_debits(db, user_id, weeks * 7, now) if t.category in DISCRETIONARY]

    groups: dict[str, _Group] = defaultdict(lambda: _Group("", "", "merchant"))
    for t in debits:
        key = _merchant_key(t)
        if not key:
            continue
        g = groups[key.lower()]
        if not g.label:
            g.label, g.category = key, t.category
        g.add(t)

    out = []
    for g in sorted(groups.values(), key=lambda g: (-g.total, g.label.lower())):
        per_week = g.count / weeks
        if per_week < min_per_week:
            continue
        cuts = min(cuts_per_week, int(per_week))
        avg = g.total / g.count
        projection = habit_opportunity_cost(avg, cuts, years=years, annual_return_pct=rate_pct)
        out.append({
            "merchant": g.label,
            "category": g.category,
            "times_per_week": round(per_week, 1),
            "avg_ticket": float(avg.quantize(Decimal("0.01"))),
            "suggested_cuts_per_week": cuts,
            **{k: projection[k] for k in ("monthly_saving", "yearly_saving",
                                         "projection_years", "projection_rate_pct",
                                         "projected_value")},
            "alternatives": ALTERNATIVES.get(g.category, []),
        })
    return {
        "weeks_analysed": weeks,
        "habits": out,
        "disclaimer": (
            "Projected value is an educational SIP simulation at an assumed rate; "
            "it is not investment advice."
        ),
    }
