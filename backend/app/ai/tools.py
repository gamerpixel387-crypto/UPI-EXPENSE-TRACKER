"""Tool definitions the voice assistant may call, and their dispatcher.

Schemas are ``strict`` so Claude cannot send malformed arguments; local models are not
held to that, so ``clean_args`` checks every call against the schema first. Optional
parameters are nullable and still listed in ``required`` (a strict-mode
requirement). Every number in a tool result comes from SQL or
``app.finance.calculators``.
"""

from __future__ import annotations

import json
from datetime import datetime
from decimal import Decimal
from typing import Any

from sqlalchemy import func, or_, select
from sqlalchemy.orm import Session

from app.finance import calculators as calc
from app.ledger import TIMEFRAMES, get_spending_summary, get_upcoming_dues
from app.models import CATEGORIES, LoanOrDue, User
from app.timeutil import to_ist, utcnow

_num_or_null = {"type": ["number", "null"]}

TOOLS: list[dict[str, Any]] = [
    {
        "name": "get_spending_summary",
        "description": (
            "Exact UPI spending totals from the user's ledger for a timeframe, optionally "
            "filtered by category and/or merchant names (e.g. ['swiggy','zomato']). Returns "
            "total, count, top merchants, per-category totals and remaining budget."
        ),
        "strict": True,
        "input_schema": {
            "type": "object",
            "properties": {
                "timeframe": {"type": "string", "enum": list(TIMEFRAMES)},
                "category": {"type": ["string", "null"], "enum": [*CATEGORIES, None]},
                "merchants": {"type": ["array", "null"], "items": {"type": "string"}},
            },
            "required": ["timeframe", "category", "merchants"],
            "additionalProperties": False,
        },
    },
    {
        "name": "simulate_emi_prepayment",
        "description": (
            "Simulate paying a fixed extra amount every month on a loan. Either pass "
            "loan_name to use one of the user's saved loans (principal, rate and EMI are "
            "read from their records), or pass principal, annual_rate and tenure_months for "
            "a hypothetical loan. Returns months saved, interest saved and new debt-free date."
        ),
        "strict": True,
        "input_schema": {
            "type": "object",
            "properties": {
                "loan_name": {"type": ["string", "null"]},
                "principal": _num_or_null,
                "annual_rate": _num_or_null,
                "tenure_months": {"type": ["integer", "null"]},
                "extra_monthly_payment": {"type": "number"},
            },
            "required": ["loan_name", "principal", "annual_rate", "tenure_months",
                         "extra_monthly_payment"],
            "additionalProperties": False,
        },
    },
    {
        "name": "simulate_sip_wealth",
        "description": (
            "Educational projection of a monthly SIP at an assumed annual return. Returns "
            "invested amount, wealth gained and maturity value. Not a fund recommendation."
        ),
        "strict": True,
        "input_schema": {
            "type": "object",
            "properties": {
                "monthly_investment": {"type": "number"},
                "annual_return_pct": {"type": "number"},
                "years": {"type": "number"},
            },
            "required": ["monthly_investment", "annual_return_pct", "years"],
            "additionalProperties": False,
        },
    },
    {
        "name": "calculate_budget_allocation",
        "description": (
            "50-30-20 budget split with EMIs counted under needs, plus an emergency fund "
            "target. Pass null for monthly_income or fixed_emis to use the user's saved "
            "income and the sum of their saved loan EMIs."
        ),
        "strict": True,
        "input_schema": {
            "type": "object",
            "properties": {"monthly_income": _num_or_null, "fixed_emis": _num_or_null},
            "required": ["monthly_income", "fixed_emis"],
            "additionalProperties": False,
        },
    },
    {
        "name": "get_upcoming_dues",
        "description": (
            "The user's loan EMIs, credit card bills and subscriptions due in the next month, "
            "with the total monthly EMI and the total interest being paid this month across "
            "all loans."
        ),
        "strict": True,
        "input_schema": {"type": "object", "properties": {}, "required": [],
                         "additionalProperties": False},
    },
]

TOOL_NAMES = {t["name"] for t in TOOLS}


class ToolError(Exception):
    """A user-facing problem with tool arguments (sent back as is_error)."""


_JSON_TYPES: dict[str, tuple[type, ...]] = {
    "string": (str,), "number": (int, float), "integer": (int,), "array": (list,),
}


def clean_args(name: str, args: dict[str, Any]) -> dict[str, Any]:
    """Arguments that fit the tool's schema, or a ToolError the model can act on.

    Repairs what small models get wrong (the string "None" for null, "3000" for
    3000, a lone string for a list) and never guesses a missing figure.
    """
    schema = next((t["input_schema"] for t in TOOLS if t["name"] == name), None)
    if schema is None:
        raise ToolError(f"Unknown tool {name}")
    out: dict[str, Any] = {}
    for key, spec in schema["properties"].items():
        types = spec["type"] if isinstance(spec["type"], list) else [spec["type"]]
        value = args.get(key)
        if isinstance(value, str) and value.strip().lower() in {"", "none", "null"}:
            value = None
        if isinstance(value, str) and "array" in types:
            value = [value]
        if isinstance(value, str) and ("number" in types or "integer" in types):
            try:
                value = float(value.replace(",", "").replace("₹", "").strip())
            except ValueError:
                raise ToolError(f"{key} must be a number.") from None
        if "integer" in types and isinstance(value, float) and value.is_integer():
            value = int(value)
        if value is None:
            if "null" not in types:
                raise ToolError(f"{key} is required.")
        elif isinstance(value, bool) or not isinstance(
                value, tuple(p for t in types for p in _JSON_TYPES.get(t, ()))):
            raise ToolError(f"{key} must be {' or '.join(types)}.")
        elif isinstance(value, list):
            value = [str(v) for v in value if str(v).strip().lower() not in {"", "none", "null"}] or None
        if "enum" in spec and value not in spec["enum"]:
            raise ToolError(f"{key} must be one of {[e for e in spec['enum'] if e]}.")
        out[key] = value
    return out


def _find_loan(db: Session, user_id: int, name: str) -> LoanOrDue:
    term = f"%{name.strip().lower()}%"
    loans = db.scalars(
        select(LoanOrDue).where(
            LoanOrDue.user_id == user_id,
            or_(func.lower(LoanOrDue.name).like(term), func.lower(LoanOrDue.loan_type).like(term)),
        )
    ).all()
    if not loans:
        saved = db.scalars(select(LoanOrDue.name).where(LoanOrDue.user_id == user_id)).all()
        raise ToolError(f"No saved loan matches '{name}'. Saved loans: {saved or 'none'}.")
    if len(loans) > 1:
        raise ToolError(f"'{name}' matches several loans: {[l.name for l in loans]}. Ask which one.")
    return loans[0]


def run_tool(db: Session, user_id: int, name: str, args: dict[str, Any],
             now: datetime | None = None) -> dict[str, Any]:
    now = now or utcnow()
    today = to_ist(now).date()

    if name == "get_spending_summary":
        return get_spending_summary(db, user_id, args["timeframe"], args.get("category"),
                                    args.get("merchants"), now)

    if name == "simulate_emi_prepayment":
        extra = args["extra_monthly_payment"]
        if args.get("loan_name"):
            loan = _find_loan(db, user_id, args["loan_name"])
            result = calc.simulate_prepayment_for_emi(
                loan.principal_remaining, loan.interest_rate_pa, loan.emi_amount, extra, today)
            return {"loan_name": loan.name, **result}
        missing = [k for k in ("principal", "annual_rate", "tenure_months") if args.get(k) is None]
        if missing:
            raise ToolError(f"Need {missing} (or a saved loan_name) to simulate.")
        return calc.simulate_emi_prepayment(args["principal"], args["annual_rate"],
                                            args["tenure_months"], extra, today)

    if name == "simulate_sip_wealth":
        return calc.simulate_sip_wealth(args["monthly_investment"], args["annual_return_pct"],
                                        args["years"])

    if name == "calculate_budget_allocation":
        income = args.get("monthly_income")
        if income is None:
            user = db.get(User, user_id)
            if user is None or user.monthly_income is None:
                raise ToolError("The user's monthly income is not saved. Ask for it.")
            income = user.monthly_income
        emis = args.get("fixed_emis")
        if emis is None:
            emis = db.scalar(select(func.coalesce(func.sum(LoanOrDue.emi_amount), 0))
                             .where(LoanOrDue.user_id == user_id))
        return calc.calculate_budget_allocation(income, Decimal(str(emis)))

    if name == "get_upcoming_dues":
        return get_upcoming_dues(db, user_id, now)

    raise ToolError(f"Unknown tool {name}")


def execute(db: Session, user_id: int, name: str, args: dict[str, Any],
            now: datetime | None = None) -> tuple[dict[str, Any] | None, str, bool]:
    """Run a tool and return (result, content_for_model, is_error)."""
    try:
        result = run_tool(db, user_id, name, clean_args(name, args), now)
    except (ToolError, calc.CalculatorError, ValueError, KeyError) as exc:
        return None, f"Error: {exc}", True
    return result, json.dumps(result, default=str, ensure_ascii=False), False
