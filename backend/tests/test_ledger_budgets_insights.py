from datetime import datetime, timedelta
from decimal import Decimal

import pytest

from app import budgets, insights, ledger
from app.models import Budget, LoanOrDue, Transaction
from app.timeutil import period_bounds
from tests.conftest import NOW


def add(db, user, amount, merchant, category, when, type_="DEBIT"):
    db.add(Transaction(user_id=user.id, amount=Decimal(str(amount)), type=type_,
                       merchant_name=merchant, category=category, source="NOTIFICATION",
                       timestamp=when))
    db.commit()


# ------------------------------------------------------------- periods


def test_period_bounds_use_ist_midnight():
    # NOW is 14:30 IST on Mon 14 Dec 2026. IST midnight = 18:30 UTC previous day.
    assert period_bounds("today", NOW) == (datetime(2026, 12, 13, 18, 30), datetime(2026, 12, 14, 18, 30))
    assert period_bounds("this_week", NOW)[0] == datetime(2026, 12, 13, 18, 30)  # Monday
    assert period_bounds("this_month", NOW) == (datetime(2026, 11, 30, 18, 30), datetime(2026, 12, 31, 18, 30))
    assert period_bounds("last_month", NOW) == (datetime(2026, 10, 31, 18, 30), datetime(2026, 11, 30, 18, 30))
    assert period_bounds("last_7_days", NOW) == (NOW - timedelta(days=7), NOW)
    assert period_bounds("last_30_days", NOW)[0] == NOW - timedelta(days=30)
    with pytest.raises(ValueError):
        period_bounds("forever", NOW)


def test_late_night_utc_payment_counts_for_next_ist_day(db, user):
    # 19:00 UTC on 13 Dec = 00:30 IST on 14 Dec -> belongs to "today".
    add(db, user, 100, "Swiggy", "Food & Dining", datetime(2026, 12, 13, 19, 0))
    add(db, user, 50, "Swiggy", "Food & Dining", datetime(2026, 12, 13, 18, 0))  # 23:30 IST 13th
    s = ledger.get_spending_summary(db, user.id, "today", now=NOW)
    assert s["total_spent"] == 100.0 and s["transaction_count"] == 1


# ------------------------------------------------------------- summary


def test_spending_summary_filters_and_budget(db, user):
    add(db, user, 300, "Swiggy", "Food & Dining", NOW - timedelta(hours=2))
    add(db, user, 200, "Zomato", "Food & Dining", NOW - timedelta(hours=1))
    add(db, user, 1000, "Rahul", "Transfers", NOW - timedelta(hours=1))
    add(db, user, 999, "Myntra", "Shopping/Impulse", NOW - timedelta(days=40))
    add(db, user, 5000, "Salary", "Other", NOW - timedelta(hours=3), type_="CREDIT")
    db.add(Budget(user_id=user.id, period="MONTHLY", limit_amount=Decimal("1000")))
    db.commit()

    s = ledger.get_spending_summary(db, user.id, "this_month", now=NOW)
    assert s["total_spent"] == 1500.0 and s["transaction_count"] == 3
    assert s["top_merchants"][0] == {"merchant": "Rahul", "total": 1000.0, "count": 1}
    # Transfers don't count against a spending limit.
    assert s["budget"] == {"spent_against_limit": 500.0, "period": "MONTHLY", "limit": 1000.0,
                           "remaining": 500.0, "over_by": 0.0, "pct_used": 50.0}

    food = ledger.get_spending_summary(db, user.id, "this_month",
                                       merchants=["swiggy", "ZOMATO"], now=NOW)
    assert food["total_spent"] == 500.0 and food["budget"] is None

    cat = ledger.get_spending_summary(db, user.id, "this_month", category="Food & Dining", now=NOW)
    assert cat["total_spent"] == 500.0 and cat["budget"] is None  # no category budget set
    assert cat["from"] == "2026-12-01" and cat["to"] == "2026-12-14"

    with pytest.raises(ValueError):
        ledger.get_spending_summary(db, user.id, "yesterday", now=NOW)


def test_summary_over_budget(db, user):
    add(db, user, 1500, "Amazon", "Shopping/Impulse", NOW - timedelta(hours=1))
    db.add(Budget(user_id=user.id, period="DAILY", category="Shopping/Impulse",
                  limit_amount=Decimal("1000")))
    db.commit()
    s = ledger.get_spending_summary(db, user.id, "today", category="Shopping/Impulse", now=NOW)
    assert s["budget"]["over_by"] == 500.0 and s["budget"]["remaining"] == 0.0


# --------------------------------------------------------------- dues


def test_upcoming_dues_and_total_interest(db, user):
    db.add_all([
        LoanOrDue(user_id=user.id, loan_type="HOME", name="Home loan",
                  principal_remaining=Decimal("2400000"), interest_rate_pa=Decimal("8.5"),
                  emi_amount=Decimal("21000"), due_day_of_month=5),
        LoanOrDue(user_id=user.id, loan_type="PERSONAL", name="Personal loan",
                  principal_remaining=Decimal("120000"), interest_rate_pa=Decimal("14"),
                  emi_amount=Decimal("6000"), due_day_of_month=31),
        LoanOrDue(user_id=user.id, loan_type="SUBSCRIPTION", name="Netflix",
                  emi_amount=Decimal("649"), due_day_of_month=14),
    ])
    db.commit()
    d = ledger.get_upcoming_dues(db, user.id, now=NOW)
    assert [x["name"] for x in d["dues"]] == ["Netflix", "Personal loan", "Home loan"]
    assert d["dues"][0]["due_date"] == "2026-12-14" and d["dues"][0]["days_until_due"] == 0
    assert d["dues"][1]["due_date"] == "2026-12-31"
    assert d["dues"][2]["due_date"] == "2027-01-05"
    # 2,400,000 * 8.5/1200 = 17,000 ; 120,000 * 14/1200 = 1,400
    assert d["total_monthly_interest"] == 18_400.0
    assert d["total_monthly_emi"] == 27_649.0


def test_due_day_clamps_in_february(db, user):
    db.add(LoanOrDue(user_id=user.id, loan_type="CAR", name="Car", emi_amount=Decimal("1"),
                     due_day_of_month=31))
    db.commit()
    d = ledger.get_upcoming_dues(db, user.id, now=datetime(2027, 2, 10, 6, 0))
    assert d["dues"][0]["due_date"] == "2027-02-28"


def test_dues_outside_window_are_omitted_but_counted(db, user):
    db.add(LoanOrDue(user_id=user.id, loan_type="HOME", name="Home", emi_amount=Decimal("10"),
                     due_day_of_month=20))
    db.commit()
    d = ledger.get_upcoming_dues(db, user.id, now=NOW, days_ahead=3)
    assert d["dues"] == [] and d["loan_count"] == 1


# ------------------------------------------------------------- budgets


def test_budget_status_and_nudge(db, user):
    budgets.upsert_budget(db, user.id, "DAILY", Decimal("700"), None, 80)
    budgets.upsert_budget(db, user.id, "MONTHLY", Decimal("20000"), None, 80)
    budgets.upsert_budget(db, user.id, "WEEKLY", Decimal("300"), "Food & Dining", 80)
    add(db, user, 560, "Swiggy", "Food & Dining", NOW - timedelta(hours=1))
    add(db, user, 2000, "Mom", "Transfers", NOW - timedelta(hours=1))

    st = budgets.compute_status(db, user.id, NOW)
    assert [r["period"] for r in st["budgets"]] == ["DAILY", "WEEKLY", "MONTHLY"]
    daily = st["budgets"][0]
    assert daily["spent"] == 560.0 and daily["pct_used"] == 80.0 and daily["threshold_crossed"]
    assert st["budgets"][1]["exceeded"] is True
    assert st["nudge"] == {"should_nudge": True, "remaining_today": 140.0,
                           "message": "Only Rs 140.00 left in today's budget."}


def test_nudge_over_budget_and_under_threshold(db, user):
    budgets.upsert_budget(db, user.id, "DAILY", Decimal("500"), None, 80)
    add(db, user, 100, "Cafe", "Food & Dining", NOW - timedelta(hours=1))
    assert budgets.compute_status(db, user.id, NOW)["nudge"]["should_nudge"] is False
    add(db, user, 650, "Cafe", "Food & Dining", NOW - timedelta(minutes=5))
    n = budgets.compute_status(db, user.id, NOW)["nudge"]
    assert n["should_nudge"] and n["message"] == "You are Rs 250.00 over today's budget."


def test_no_daily_budget_means_no_nudge(db, user):
    assert budgets.compute_status(db, user.id, NOW)["nudge"]["remaining_today"] is None


def test_upsert_updates_existing_and_status_cache_invalidates(db, user):
    b1 = budgets.upsert_budget(db, user.id, "DAILY", Decimal("500"), None, 80)
    first = budgets.get_status(db, user.id, NOW)
    assert budgets.get_status(db, user.id, NOW) is first  # cached
    b2 = budgets.upsert_budget(db, user.id, "DAILY", Decimal("900"), None, 90)
    assert b1.id == b2.id
    assert budgets.get_status(db, user.id, NOW)["budgets"][0]["limit"] == 900.0


def test_memory_cache_expiry(monkeypatch):
    cache = budgets.MemoryCache()
    cache.set("budget:1:x", {"a": 1})
    monkeypatch.setattr(budgets.time, "monotonic", lambda: 10**12)
    assert cache.get("budget:1:x") is None


def test_get_cache_defaults_to_memory(monkeypatch):
    budgets._cache = None
    assert isinstance(budgets.get_cache(), budgets.MemoryCache)


# ------------------------------------------------------------- insights


def test_leak_audit_finds_top_recurring_leaks(db, user):
    for i in range(14):  # late-night delivery, 23:00 IST = 17:30 UTC
        add(db, user, 300, "Swiggy" if i % 2 else "Zomato", "Food & Dining",
            datetime(2026, 12, 13, 17, 30) - timedelta(days=i))
    for i in range(5):
        add(db, user, 180, "Uber", "Commute/Fuel", NOW - timedelta(days=i, hours=3))
    for i in range(2):
        add(db, user, 2000, "Myntra", "Shopping/Impulse", NOW - timedelta(days=i))
    add(db, user, 5000, "Landlord", "Transfers", NOW - timedelta(days=2))
    add(db, user, 999, "Old", "Food & Dining", NOW - timedelta(days=45))

    a = insights.leak_audit(db, user.id, NOW)
    assert a["transactions_scanned"] == 21
    top = a["leaks"][0]
    assert top["kind"] == "late_night" and top["total"] == 4200.0 and top["count"] == 14
    assert top["headline"] == ("You spent Rs 4,200 on late-night food across 14 orders "
                               "in the last 30 days.")
    labels = [l["label"] for l in a["leaks"]]
    assert labels == ["Late-night food orders", "Swiggy", "Zomato"]
    assert "Myntra" not in labels  # only 2 purchases: big, but not a recurring leak


def test_expenses_without_a_payee_are_not_grouped_as_one_merchant(db, user):
    for i in range(20):
        add(db, user, 90, None, "Groceries", NOW - timedelta(days=i, hours=1))
    a = insights.leak_audit(db, user.id, NOW)
    assert a["leaks"] == [] and a["discretionary_spend"] == 1800.0
    assert insights.habit_suggestions(db, user.id, NOW)["habits"] == []


def test_leak_audit_empty(db, user):
    assert insights.leak_audit(db, user.id, NOW)["leaks"] == []


def test_habit_suggestions(db, user):
    for i in range(20):  # 5 per week over 4 weeks
        add(db, user, 250, "Starbucks", "Food & Dining", NOW - timedelta(days=i, hours=1))
    for i in range(4):
        add(db, user, 400, "Uber", "Commute/Fuel", NOW - timedelta(days=i * 7))
    h = insights.habit_suggestions(db, user.id, NOW)
    assert len(h["habits"]) == 1
    s = h["habits"][0]
    assert s["merchant"] == "Starbucks" and s["times_per_week"] == 5.0
    assert s["monthly_saving"] == 3250.0 and s["yearly_saving"] == 39000.0
    assert s["projected_value"] == pytest.approx(141_399.85, abs=0.01)
    assert s["alternatives"]
