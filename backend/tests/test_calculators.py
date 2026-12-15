"""Calculator tests. Reference values were cross-checked against an independent
float implementation and public calculators (e.g. EMI Rs 8,678.23 for Rs 10L at
8.5% over 20 years; SIP Rs 11,61,695 for Rs 5,000/month at 12% for 10 years)."""

from datetime import date
from decimal import Decimal

import pytest

from app.finance import calculators as c

# ------------------------------------------------------------------ EMI


def test_emi_matches_standard_formula_rounded_up():
    assert c.calculate_emi(1_000_000, 8.5, 240) == Decimal("8678.24")  # raw 8678.2323
    assert c.calculate_emi(500_000, 10.5, 60) == Decimal("10746.96")  # raw 10746.9502


def test_emi_zero_rate_is_straight_division():
    assert c.calculate_emi(120_000, 0, 12) == Decimal("10000.00")
    assert c.calculate_emi(100, 0, 3) == Decimal("33.34")  # rounded up so it closes


@pytest.mark.parametrize("p,r,n", [
    (1_000_000, 8.5, 240), (500_000, 10.5, 60), (100, 0, 3), (25_000, 36, 6),
    (5_000_000, 9.15, 360), (1, 12, 1), (99_999.99, 15.75, 37),
])
def test_rounded_up_emi_always_closes_in_exactly_tenure(p, r, n):
    emi = c.calculate_emi(p, r, n)
    sched = c.amortize(Decimal(str(p)), Decimal(str(r)), emi)
    assert sched.months == n
    assert Decimal(0) < sched.final_payment <= emi
    # Ledger identity: everything paid = principal + interest, to the paisa.
    assert sched.total_paid == Decimal(str(p)) + sched.total_interest


@pytest.mark.parametrize("args,msg", [
    ((0, 8, 12), "principal"), ((-5, 8, 12), "principal"), ((1000, -1, 12), "annual_rate"),
    ((1000, 8, 0), "tenure_months"), ((1000, 8, 601), "tenure_months"),
    ((1000, 8, 12.5), "whole number"), ((1000, 8, True), "whole number"),
    (("abc", 8, 12), "principal must be a number"), ((float("nan"), 8, 12), "finite"),
    ((True, 8, 12), "principal must be a number"), ((float("inf"), 8, 12), "finite"),
])
def test_emi_rejects_bad_input(args, msg):
    with pytest.raises(c.CalculatorError, match=msg):
        c.calculate_emi(*args)


def test_amortize_rejects_payment_below_interest():
    with pytest.raises(c.CalculatorError, match="never close"):
        c.amortize(Decimal("1000000"), Decimal("12"), Decimal("10000"))  # interest is 10,000


def test_amortize_rejects_schedule_longer_than_cap():
    with pytest.raises(c.CalculatorError, match="maximum tenure"):
        c.amortize(Decimal("1000000"), Decimal("0"), Decimal("1"), max_months=600)


# ---------------------------------------------------------- prepayment


def test_prepayment_home_loan_reference_case():
    r = c.simulate_emi_prepayment(1_000_000, 8.5, 240, 3000, start_date=date(2026, 12, 14))
    assert r["emi"] == 8678.24
    assert r["original_tenure_months"] == 240
    assert r["new_tenure_months"] == 133
    assert r["months_saved"] == 107
    assert r["original_total_interest"] == pytest.approx(1_082_772.87, abs=0.05)
    assert r["new_total_interest"] == pytest.approx(543_311.24, abs=0.05)
    assert r["interest_saved"] == pytest.approx(
        r["original_total_interest"] - r["new_total_interest"], abs=0.01)
    assert r["original_debt_free_date"] == "2046-12-14"
    assert r["new_debt_free_date"] == "2038-01-14"
    assert r["new_monthly_outflow"] == 11678.24


def test_prepayment_zero_extra_changes_nothing():
    r = c.simulate_emi_prepayment(500_000, 10.5, 60, 0, start_date=date(2026, 1, 31))
    assert r["months_saved"] == 0
    assert r["interest_saved"] == 0
    assert r["original_debt_free_date"] == r["new_debt_free_date"] == "2031-01-31"


def test_prepayment_extra_larger_than_loan_closes_in_one_month():
    r = c.simulate_emi_prepayment(10_000, 12, 12, 50_000, start_date=date(2026, 1, 1))
    assert r["new_tenure_months"] == 1
    assert r["new_total_interest"] == 100.0  # one month at 1%


def test_prepayment_defaults_start_date_to_today():
    r = c.simulate_emi_prepayment(10_000, 12, 12, 0)
    assert r["original_debt_free_date"] == c.add_months(date.today(), 12).isoformat()


@pytest.mark.parametrize("kwargs,msg", [
    ({"extra_monthly_payment": -1}, "extra_monthly_payment"),
    ({"emi_amount": 0}, "emi_amount"),
    ({"principal": 0}, "principal"),
    ({"annual_rate": -2}, "annual_rate"),
])
def test_prepayment_for_emi_validation(kwargs, msg):
    base = {"principal": 100_000, "annual_rate": 10, "emi_amount": 5_000,
            "extra_monthly_payment": 0}
    with pytest.raises(c.CalculatorError, match=msg):
        c.simulate_prepayment_for_emi(**{**base, **kwargs})


def test_prepayment_for_emi_derives_tenure_from_schedule():
    emi = c.calculate_emi(1_000_000, 8.5, 240)
    r = c.simulate_prepayment_for_emi(1_000_000, 8.5, emi, 3000, date(2026, 12, 14))
    assert r["original_tenure_months"] == 240
    assert r["new_tenure_months"] == 133


# ------------------------------------------------------------------ SIP


def test_sip_reference_values():
    r = c.simulate_sip_wealth(5000, 12, 10)
    assert r["maturity_value"] == 1_161_695.38
    assert r["invested_amount"] == 600_000.0
    assert r["wealth_gained"] == 561_695.38
    assert r["months"] == 120
    assert "not investment advice" in r["disclaimer"]


def test_sip_three_year_habit_case():
    assert c.simulate_sip_wealth(3000, 12, 3)["maturity_value"] == 130_522.94


def test_sip_zero_return_is_just_contributions():
    r = c.simulate_sip_wealth(1000, 0, 2)
    assert r["maturity_value"] == 24_000.0 and r["wealth_gained"] == 0.0


def test_sip_fractional_years_in_whole_months():
    assert c.simulate_sip_wealth(1000, 0, 1.5)["months"] == 18


@pytest.mark.parametrize("args,msg", [
    ((0, 12, 10), "monthly_investment"), ((1000, -1, 10), "annual_return_pct"),
    ((1000, 51, 10), "annual_return_pct"), ((1000, 12, 0), "years"),
    ((1000, 12, 51), "years"), ((1000, 12, 1.3), "whole number of months"),
])
def test_sip_rejects_bad_input(args, msg):
    with pytest.raises(c.CalculatorError, match=msg):
        c.simulate_sip_wealth(*args)


# --------------------------------------------------------------- budget


def test_budget_503020_without_emis():
    r = c.calculate_budget_allocation(80_000, 0)
    assert r["needs"] == {"total": 40_000.0, "emis": 0.0, "essentials_after_emis": 40_000.0}
    assert r["wants"] == 24_000.0
    assert r["savings_and_investments"] == 16_000.0
    assert r["emergency_fund_target"] == 240_000.0
    assert r["warnings"] == [] and r["shortfall"] == 0.0


def test_budget_split_always_sums_to_income_with_odd_paise():
    r = c.calculate_budget_allocation("33333.33", 0)
    total = Decimal(str(r["needs"]["total"])) + Decimal(str(r["wants"])) + \
        Decimal(str(r["savings_and_investments"]))
    assert total == Decimal("33333.33")


def test_budget_emis_inside_needs():
    r = c.calculate_budget_allocation(100_000, 30_000)
    assert r["needs"]["essentials_after_emis"] == 20_000.0
    assert r["emi_to_income_pct"] == 30.0
    assert r["warnings"] == []


def test_budget_emis_overflow_into_wants_then_savings():
    r = c.calculate_budget_allocation(100_000, 85_000)
    assert r["needs"]["total"] == 85_000.0
    assert r["wants"] == 0.0
    assert r["savings_and_investments"] == 15_000.0
    assert r["needs"]["essentials_after_emis"] == 0.0
    assert len(r["warnings"]) == 2  # >40% and overflow


def test_budget_emis_exceed_income():
    r = c.calculate_budget_allocation(50_000, 60_000)
    assert r["shortfall"] == 10_000.0
    assert r["wants"] == 0.0 and r["savings_and_investments"] == 0.0
    assert any("total income" in w for w in r["warnings"])


@pytest.mark.parametrize("args,msg", [((0, 0), "monthly_income"), ((1000, -1), "fixed_emis")])
def test_budget_rejects_bad_input(args, msg):
    with pytest.raises(c.CalculatorError, match=msg):
        c.calculate_budget_allocation(*args)


# ---------------------------------------------------------------- habits


def test_habit_opportunity_cost():
    r = c.habit_opportunity_cost(250, 3)
    assert r["monthly_saving"] == 3250.0
    assert r["yearly_saving"] == 39_000.0
    assert r["projected_value"] == pytest.approx(141_399.85, abs=0.01)


def test_habit_rejects_non_positive():
    with pytest.raises(c.CalculatorError):
        c.habit_opportunity_cost(0, 3)


def test_loan_monthly_interest():
    assert c.loan_monthly_interest(1_200_000, 9) == 9000.0
    with pytest.raises(c.CalculatorError):
        c.loan_monthly_interest(-1, 9)


# ------------------------------------------------------------ add_months


@pytest.mark.parametrize("start,months,expected", [
    (date(2026, 1, 31), 1, date(2026, 2, 28)),
    (date(2028, 1, 31), 1, date(2028, 2, 29)),
    (date(2026, 12, 15), 1, date(2027, 1, 15)),
    (date(2026, 11, 30), 1, date(2026, 12, 30)),
    (date(2026, 3, 31), -1, date(2026, 2, 28)),
    (date(2026, 5, 10), 24, date(2028, 5, 10)),
])
def test_add_months(start, months, expected):
    assert c.add_months(start, months) == expected
