"""Deterministic financial calculators.

Every number the voice assistant speaks comes from here (or from ledger SQL).
The LLM never does arithmetic: it picks a tool, fills parameters, and narrates
the returned values.

All math uses ``Decimal`` so results are reproducible to the paisa and do not
drift with float rounding. Money is rounded with ROUND_HALF_UP to 2 places at
each step where a real bank would round (monthly interest, EMI).
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import date
from decimal import ROUND_CEILING, ROUND_HALF_UP, Decimal, getcontext
from typing import Any

getcontext().prec = 34

PAISA = Decimal("0.01")
ZERO = Decimal("0")
HUNDRED = Decimal("100")
TWELVE = Decimal("12")

# Hard ceiling on schedule length so a bad input can never loop for long.
MAX_TENURE_MONTHS = 600  # 50 years

SIP_DISCLAIMER = (
    "Educational simulation only. Returns are assumed, not guaranteed, and this "
    "is not investment advice or a recommendation of any security or scheme."
)


class CalculatorError(ValueError):
    """Raised for inputs that make a calculation meaningless."""


def _d(value: Any, name: str) -> Decimal:
    if isinstance(value, bool):
        raise CalculatorError(f"{name} must be a number")
    try:
        result = Decimal(str(value))
    except Exception as exc:  # decimal.InvalidOperation and friends
        raise CalculatorError(f"{name} must be a number") from exc
    if not result.is_finite():
        raise CalculatorError(f"{name} must be finite")
    return result


def _money(value: Decimal) -> Decimal:
    return value.quantize(PAISA, rounding=ROUND_HALF_UP)


def _f(value: Decimal) -> float:
    """Serialise a rounded Decimal for JSON/tool output."""
    return float(_money(value))


def add_months(start: date, months: int) -> date:
    """Calendar month arithmetic, clamping the day (31 Jan + 1 -> 28/29 Feb)."""
    month_index = start.month - 1 + months
    year = start.year + month_index // 12
    month = month_index % 12 + 1
    if month == 12:
        next_month_first = date(year + 1, 1, 1)
    else:
        next_month_first = date(year, month + 1, 1)
    last_day = (next_month_first - date.resolution).day
    return date(year, month, min(start.day, last_day))


# --------------------------------------------------------------------------- EMI


def monthly_rate(annual_rate_pct: Decimal) -> Decimal:
    return annual_rate_pct / TWELVE / HUNDRED


def calculate_emi(principal: Any, annual_rate: Any, tenure_months: int) -> Decimal:
    """Standard reducing-balance EMI, rounded *up* to the paisa.

    Rounding up guarantees the loan closes within ``tenure_months``; the final
    instalment absorbs the sub-paisa difference (as Indian lenders do).
    """
    p = _d(principal, "principal")
    rate = _d(annual_rate, "annual_rate")
    if p <= ZERO:
        raise CalculatorError("principal must be greater than 0")
    if rate < ZERO:
        raise CalculatorError("annual_rate cannot be negative")
    if isinstance(tenure_months, bool) or not isinstance(tenure_months, int):
        raise CalculatorError("tenure_months must be a whole number")
    if not 0 < tenure_months <= MAX_TENURE_MONTHS:
        raise CalculatorError(f"tenure_months must be between 1 and {MAX_TENURE_MONTHS}")

    r = monthly_rate(rate)
    if r == ZERO:
        raw = p / Decimal(tenure_months)
    else:
        growth = (1 + r) ** tenure_months
        raw = p * r * growth / (growth - 1)
    return raw.quantize(PAISA, rounding=ROUND_CEILING)


@dataclass(frozen=True)
class AmortizationResult:
    months: int
    total_interest: Decimal
    total_paid: Decimal
    final_payment: Decimal


def amortize(
    principal: Decimal,
    annual_rate: Decimal,
    payment: Decimal,
    max_months: int = MAX_TENURE_MONTHS,
) -> AmortizationResult:
    """Run a month-by-month schedule with a fixed monthly payment.

    Interest is charged on the opening balance each month and rounded to the
    paisa. The last payment is only what is still owed.
    """
    r = monthly_rate(annual_rate)
    balance = principal
    total_interest = ZERO
    total_paid = ZERO
    months = 0
    final_payment = ZERO

    first_interest = _money(balance * r)
    if payment <= first_interest:
        raise CalculatorError(
            "monthly payment does not cover the interest, so the loan would never close"
        )

    while balance > ZERO:
        if months >= max_months:
            raise CalculatorError("loan does not close within the maximum tenure")
        interest = _money(balance * r)
        due = balance + interest
        pay = payment if payment < due else due
        balance = due - pay
        total_interest += interest
        total_paid += pay
        final_payment = pay
        months += 1

    return AmortizationResult(months, total_interest, total_paid, final_payment)


def simulate_emi_prepayment(
    principal: Any,
    annual_rate: Any,
    tenure_months: int,
    extra_monthly_payment: Any,
    start_date: date | None = None,
) -> dict[str, Any]:
    """Compare a loan at its normal EMI with EMI + a fixed extra each month."""
    emi = calculate_emi(principal, annual_rate, tenure_months)
    return simulate_prepayment_for_emi(
        principal, annual_rate, emi, extra_monthly_payment, start_date
    )


def simulate_prepayment_for_emi(
    principal: Any,
    annual_rate: Any,
    emi_amount: Any,
    extra_monthly_payment: Any,
    start_date: date | None = None,
) -> dict[str, Any]:
    """Same comparison for an existing loan where the EMI is known but the
    remaining tenure is not: the tenure falls out of the schedule itself."""
    p = _d(principal, "principal")
    rate = _d(annual_rate, "annual_rate")
    emi = _d(emi_amount, "emi_amount")
    extra = _d(extra_monthly_payment, "extra_monthly_payment")
    if p <= ZERO:
        raise CalculatorError("principal must be greater than 0")
    if rate < ZERO:
        raise CalculatorError("annual_rate cannot be negative")
    if emi <= ZERO:
        raise CalculatorError("emi_amount must be greater than 0")
    if extra < ZERO:
        raise CalculatorError("extra_monthly_payment cannot be negative")

    emi = _money(emi)
    baseline = amortize(p, rate, emi)
    accelerated = amortize(p, rate, emi + _money(extra))

    start = start_date or date.today()
    return {
        "emi": _f(emi),
        "extra_monthly_payment": _f(extra),
        "new_monthly_outflow": _f(emi + extra),
        "original_tenure_months": baseline.months,
        "new_tenure_months": accelerated.months,
        "months_saved": baseline.months - accelerated.months,
        "original_total_interest": _f(baseline.total_interest),
        "new_total_interest": _f(accelerated.total_interest),
        "interest_saved": _f(baseline.total_interest - accelerated.total_interest),
        "original_debt_free_date": add_months(start, baseline.months).isoformat(),
        "new_debt_free_date": add_months(start, accelerated.months).isoformat(),
    }


# --------------------------------------------------------------------------- SIP


def simulate_sip_wealth(
    monthly_investment: Any, annual_return_pct: Any, years: Any
) -> dict[str, Any]:
    """Future value of a monthly SIP, invested at the start of each month.

    FV = P * [((1 + i)^n - 1) / i] * (1 + i), with i = annual / 12 / 100.
    This is the convention used by Indian SIP calculators (AMFI-style).
    """
    p = _d(monthly_investment, "monthly_investment")
    rate = _d(annual_return_pct, "annual_return_pct")
    yrs = _d(years, "years")
    if p <= ZERO:
        raise CalculatorError("monthly_investment must be greater than 0")
    if rate < ZERO or rate > Decimal("50"):
        raise CalculatorError("annual_return_pct must be between 0 and 50")
    if yrs <= ZERO or yrs > Decimal("50"):
        raise CalculatorError("years must be between 0 and 50")
    months_d = yrs * TWELVE
    if months_d != months_d.to_integral_value():
        raise CalculatorError("years must be a whole number of months (e.g. 1.5, not 1.3)")
    n = int(months_d)

    i = monthly_rate(rate)
    if i == ZERO:
        maturity = p * n
    else:
        maturity = p * (((1 + i) ** n - 1) / i) * (1 + i)

    invested = p * n
    return {
        "monthly_investment": _f(p),
        "annual_return_pct": float(rate),
        "years": float(yrs),
        "months": n,
        "invested_amount": _f(invested),
        "wealth_gained": _f(_money(maturity) - _money(invested)),
        "maturity_value": _f(maturity),
        "disclaimer": SIP_DISCLAIMER,
    }


# --------------------------------------------------------------------- Budgeting


def calculate_budget_allocation(monthly_income: Any, fixed_emis: Any) -> dict[str, Any]:
    """50-30-20 split, with existing EMIs counted against the 50% 'needs' bucket.

    If EMIs are larger than the needs bucket, the overflow comes out of 'wants'
    first, then 'savings', and the result is flagged so the UI can warn.
    The emergency fund target is six months of needs (essentials + EMIs).
    """
    income = _d(monthly_income, "monthly_income")
    emis = _d(fixed_emis, "fixed_emis")
    if income <= ZERO:
        raise CalculatorError("monthly_income must be greater than 0")
    if emis < ZERO:
        raise CalculatorError("fixed_emis cannot be negative")

    needs = _money(income * Decimal("0.50"))
    wants = _money(income * Decimal("0.30"))
    savings = income - needs - wants  # remainder, so the three always sum to income

    overflow = emis - needs if emis > needs else ZERO
    wants_cut = min(overflow, wants)
    savings_cut = min(overflow - wants_cut, savings)
    wants -= wants_cut
    savings -= savings_cut
    needs_total = needs + wants_cut + savings_cut
    uncovered = overflow - wants_cut - savings_cut
    essentials = needs_total - emis if needs_total > emis else ZERO

    emi_ratio = (emis / income * HUNDRED).quantize(Decimal("0.1"), rounding=ROUND_HALF_UP)
    warnings: list[str] = []
    if emi_ratio > Decimal("40"):
        warnings.append("EMIs exceed 40% of income, a level lenders treat as over-leveraged.")
    if overflow > ZERO:
        warnings.append("EMIs are larger than the 50% needs bucket; wants/savings were reduced.")
    if uncovered > ZERO:
        warnings.append("EMIs are larger than total income.")

    return {
        "monthly_income": _f(income),
        "needs": {
            "total": _f(needs_total),
            "emis": _f(emis),
            "essentials_after_emis": _f(essentials),
        },
        "wants": _f(wants),
        "savings_and_investments": _f(savings),
        "emi_to_income_pct": float(emi_ratio),
        "emergency_fund_target": _f(needs_total * 6),
        "emergency_fund_months": 6,
        "shortfall": _f(uncovered),
        "warnings": warnings,
    }


# ---------------------------------------------------------- Habit opportunity cost


def habit_opportunity_cost(
    avg_ticket: Any,
    cuts_per_week: Any,
    years: int = 3,
    annual_return_pct: Any = 12,
) -> dict[str, Any]:
    """Monthly/yearly saving from cutting N purchases a week, and its SIP value."""
    ticket = _d(avg_ticket, "avg_ticket")
    cuts = _d(cuts_per_week, "cuts_per_week")
    if ticket <= ZERO or cuts <= ZERO:
        raise CalculatorError("avg_ticket and cuts_per_week must be greater than 0")

    monthly = _money(ticket * cuts * Decimal("52") / TWELVE)
    sip = simulate_sip_wealth(monthly, annual_return_pct, years)
    return {
        "avg_ticket": _f(ticket),
        "cuts_per_week": float(cuts),
        "monthly_saving": _f(monthly),
        "yearly_saving": _f(monthly * TWELVE),
        "projection_years": years,
        "projection_rate_pct": sip["annual_return_pct"],
        "projected_value": sip["maturity_value"],
        "disclaimer": SIP_DISCLAIMER,
    }


def loan_monthly_interest(principal_remaining: Any, interest_rate_pa: Any) -> float:
    """Interest component of this month's instalment on a reducing balance."""
    p = _d(principal_remaining, "principal_remaining")
    rate = _d(interest_rate_pa, "interest_rate_pa")
    if p < ZERO or rate < ZERO:
        raise CalculatorError("principal and rate cannot be negative")
    return _f(p * monthly_rate(rate))
