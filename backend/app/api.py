from __future__ import annotations

import logging
from dataclasses import asdict
from datetime import timedelta
from typing import Any

import anthropic
from fastapi import APIRouter, Depends, File, Form, Header, HTTPException, Request, UploadFile
from sqlalchemy import select
from sqlalchemy.orm import Session

from app import budgets, insights, ledger
from app.accounts import delete_account
from app.ai import assistant
from app.ai.ollama import OllamaUnavailable
from app.ai.speech import get_speech_provider
from app.auth import account_was_deleted
from app.config import get_settings
from app.db import get_db
from app.deps import current_user, premium_user, session_token
from app.finance import calculators as calc
from app.ingestion.aa import normalise_fi_account
from app.ingestion.service import ingest_batch, ingest_transaction
from app.models import AssistantUsage, LoanOrDue, Transaction, User
from app.payments import subscription as subs
from app.payments.razorpay import RazorpayGateway, verify_webhook_signature
from app.schemas import (
    AssistantQuery,
    BudgetIn,
    IngestResult,
    LoanIn,
    ProfileIn,
    TransactionIn,
    TransactionOut,
)
from app.timeutil import to_ist, utcnow

log = logging.getLogger(__name__)
router = APIRouter()

FREE_ASSISTANT_QUERIES_PER_DAY = 3


# ------------------------------------------------------------------ users


@router.get("/me")
def me(user: User = Depends(current_user)) -> dict[str, Any]:
    return {
        "id": user.id,
        "preferred_language": user.preferred_language,
        "monthly_income": float(user.monthly_income) if user.monthly_income is not None else None,
        "subscription": _subscription_view(user),
    }


@router.patch("/me")
def update_me(body: ProfileIn, user: User = Depends(current_user),
              db: Session = Depends(get_db)) -> dict[str, Any]:
    for name in body.model_fields_set:
        if name == "preferred_language" and body.preferred_language is None:
            continue  # always has a value; income may be cleared
        setattr(user, name, getattr(body, name))
    db.commit()
    return me(user)


@router.delete("/me")
def delete_me(db: Session = Depends(get_db), token: str = Depends(session_token)) -> dict[str, bool]:
    """Erase the account and all its data, for good."""
    if account_was_deleted(db, token):
        return {"ok": True}  # the first request worked, and its answer got lost
    try:
        delete_account(db, current_user(db, token), _gateway)
    except subs.PaymentsUnavailable:
        raise HTTPException(503, "We couldn't stop your AutoPay, so nothing was deleted. "
                                 "Try again in a few minutes.") from None
    return {"ok": True}


# ------------------------------------------------------------ transactions


def _after_write(user_id: int) -> None:
    budgets.get_cache().invalidate_user(user_id)


@router.post("/transactions", response_model=IngestResult)
def add_transaction(body: TransactionIn, user: User = Depends(current_user),
                    db: Session = Depends(get_db)):
    status, txn = ingest_transaction(db, user.id, body)
    _after_write(user.id)
    return {"status": status, "transaction": txn}


@router.post("/transactions/batch")
def add_transactions(body: list[TransactionIn], user: User = Depends(current_user),
                     db: Session = Depends(get_db)) -> dict[str, int]:
    if len(body) > 1000:
        raise HTTPException(413, "max 1000 transactions per batch")
    counts = ingest_batch(db, user.id, body)
    _after_write(user.id)
    return counts


@router.post("/aa/fi-data")
def aa_fi_data(accounts: list[dict[str, Any]], user: User = Depends(current_user),
               db: Session = Depends(get_db)) -> dict[str, int]:
    """Receives decrypted ReBIT FI data for this user's linked accounts."""
    items = [t for acc in accounts for t in normalise_fi_account(acc)]
    counts = ingest_batch(db, user.id, items)
    _after_write(user.id)
    return counts


@router.get("/transactions", response_model=list[TransactionOut])
def list_transactions(days: int = 30, user: User = Depends(current_user),
                      db: Session = Depends(get_db)):
    since = utcnow() - timedelta(days=min(max(days, 1), 366))
    return db.scalars(select(Transaction).where(
        Transaction.user_id == user.id, Transaction.timestamp >= since,
    ).order_by(Transaction.timestamp.desc())).all()


# ---------------------------------------------------------------- budgets


@router.put("/budgets")
def set_budget(body: BudgetIn, user: User = Depends(current_user),
               db: Session = Depends(get_db)) -> dict[str, Any]:
    b = budgets.upsert_budget(db, user.id, body.period, body.limit_amount, body.category,
                              body.alert_threshold_pct)
    return {"id": b.id}


@router.get("/budgets/status")
def budget_status(user: User = Depends(current_user), db: Session = Depends(get_db)):
    status = budgets.get_status(db, user.id)
    if not subs.has_premium(user):
        # Free tier sees its limits but not the live pre-payment nudge.
        status = {**status, "nudge": {**status["nudge"], "should_nudge": False,
                                      "locked": True}}
    return status


# ------------------------------------------------------------------ loans


@router.post("/loans", status_code=201)
def add_loan(body: LoanIn, user: User = Depends(current_user),
             db: Session = Depends(get_db)) -> dict[str, Any]:
    loan = LoanOrDue(user_id=user.id, **body.model_dump())
    db.add(loan)
    db.commit()
    return {"id": loan.id}


@router.get("/dues")
def dues(user: User = Depends(current_user), db: Session = Depends(get_db)):
    return ledger.get_upcoming_dues(db, user.id)


# --------------------------------------------------------------- insights


@router.get("/insights/leak-audit")
def leak_audit(user: User = Depends(current_user), db: Session = Depends(get_db)):
    """Free hook: shown straight after onboarding, before the paywall."""
    return insights.leak_audit(db, user.id)


@router.get("/insights/habits")
def habits(user: User = Depends(premium_user), db: Session = Depends(get_db)):
    return insights.habit_suggestions(db, user.id)


@router.get("/insights/summary")
def summary(timeframe: str = "this_month", category: str | None = None,
            user: User = Depends(current_user), db: Session = Depends(get_db)):
    try:
        return ledger.get_spending_summary(db, user.id, timeframe, category)
    except ValueError as exc:
        raise HTTPException(422, str(exc)) from None


# ------------------------------------------------------------- simulators


def _calc(fn, *args):
    try:
        return fn(*args)
    except calc.CalculatorError as exc:
        raise HTTPException(422, str(exc)) from None


@router.get("/simulate/emi-prepayment")
def sim_emi(principal: float, annual_rate: float, tenure_months: int,
            extra_monthly_payment: float, user: User = Depends(premium_user)):
    return _calc(calc.simulate_emi_prepayment, principal, annual_rate, tenure_months,
                 extra_monthly_payment, to_ist(utcnow()).date())


@router.get("/simulate/sip")
def sim_sip(monthly_investment: float, annual_return_pct: float, years: float,
            user: User = Depends(current_user)):
    return _calc(calc.simulate_sip_wealth, monthly_investment, annual_return_pct, years)


@router.get("/simulate/budget")
def sim_budget(monthly_income: float, fixed_emis: float = 0,
               user: User = Depends(current_user)):
    return _calc(calc.calculate_budget_allocation, monthly_income, fixed_emis)


# -------------------------------------------------------------- assistant


def _consume_assistant_quota(db: Session, user: User) -> None:
    if subs.has_premium(user):
        return
    today = to_ist(utcnow()).date()
    usage = db.scalar(select(AssistantUsage).where(
        AssistantUsage.user_id == user.id, AssistantUsage.ist_date == today))
    if usage is None:
        usage = AssistantUsage(user_id=user.id, ist_date=today, count=0)
        db.add(usage)
    if usage.count >= FREE_ASSISTANT_QUERIES_PER_DAY:
        raise HTTPException(402, "free assistant limit reached for today")
    usage.count += 1
    db.commit()


def _ask(db: Session, user: User, text: str, language: str) -> dict[str, Any]:
    try:
        reply = assistant.ask(db, user.id, text, language)
    except assistant.AssistantNotConfigured:
        raise HTTPException(503, "The assistant isn't set up yet.") from None
    except OllamaUnavailable:
        raise HTTPException(503, "The assistant is offline right now.") from None
    except anthropic.AuthenticationError:
        log.error("anthropic rejected the credentials; check the key or run `ant auth login`")
        raise HTTPException(503, "The assistant isn't set up correctly.") from None
    except anthropic.RateLimitError:
        raise HTTPException(503, "assistant busy, try again shortly") from None
    except anthropic.APIConnectionError:
        raise HTTPException(503, "assistant unreachable") from None
    except anthropic.APIStatusError as exc:
        log.error("anthropic error %s: %s request_id=%s", exc.status_code, exc.message,
                  getattr(exc.response, "headers", {}).get("request-id"))
        raise HTTPException(502, "assistant error") from None
    return asdict(reply)


@router.post("/assistant/query")
def assistant_query(body: AssistantQuery, user: User = Depends(current_user),
                    db: Session = Depends(get_db)):
    _consume_assistant_quota(db, user)
    return _ask(db, user, body.text, body.language or user.preferred_language)


@router.post("/assistant/voice")
async def assistant_voice(audio: UploadFile = File(...), language: str | None = Form(None),
                          speak: bool = Form(True), user: User = Depends(current_user),
                          db: Session = Depends(get_db)):
    speech = get_speech_provider()
    if speech is None:
        raise HTTPException(503, "speech provider not configured")
    data = await audio.read()
    if len(data) > 5 * 1024 * 1024:
        raise HTTPException(413, "audio too long")
    _consume_assistant_quota(db, user)
    transcript = speech.transcribe(data, audio.filename or "audio.wav",
                                   language or user.preferred_language)
    if not transcript.text:
        raise HTTPException(422, "could not hear anything")
    result = _ask(db, user, transcript.text, transcript.language)
    result["transcript"] = transcript.text
    result["language"] = transcript.language
    result["audio_base64"] = speech.synthesize(result["text"], transcript.language) if speak else None
    return result


# ----------------------------------------------------------- subscription


def _subscription_view(user: User) -> dict[str, Any]:
    def iso(d):
        return d.isoformat() + "Z" if d else None
    return {
        "status": user.subscription_status,
        "premium": subs.has_premium(user),
        "trial_available": user.trial_used_at is None,
        "trial_end_date": iso(user.trial_end_date),
        "renews_at": iso(user.current_period_end or user.trial_end_date)
        if user.subscription_status in {"trial", "active", "past_due"} else None,
        "access_until": iso(user.access_until),
    }


def _gateway() -> RazorpayGateway:
    s = get_settings()
    if not (s.razorpay_key_id and s.razorpay_key_secret):
        raise HTTPException(503, "payments not configured")
    return RazorpayGateway(s.razorpay_key_id, s.razorpay_key_secret)


@router.get("/subscription")
def get_subscription(user: User = Depends(current_user)):
    return _subscription_view(user)


@router.post("/subscription/checkout")
def checkout(plan: str = "monthly", user: User = Depends(current_user),
             db: Session = Depends(get_db)):
    if plan not in {"monthly", "yearly"}:
        raise HTTPException(422, "plan must be monthly or yearly")
    try:
        return subs.start_trial_checkout(db, user, _gateway(), plan)
    except subs.SubscriptionError as exc:
        raise HTTPException(409, str(exc)) from None
    except subs.PaymentsUnavailable:
        raise HTTPException(503, "Payments aren't responding. Try again in a few minutes.") from None


@router.post("/subscription/cancel")
def cancel_subscription(user: User = Depends(current_user), db: Session = Depends(get_db)):
    try:
        return subs.cancel(db, user, _gateway())
    except subs.SubscriptionError as exc:
        raise HTTPException(409, str(exc)) from None
    except subs.PaymentsUnavailable:
        raise HTTPException(503, "We couldn't confirm this with Razorpay. Try again in a few minutes, "
                                 "or stop AutoPay in your UPI app.") from None


@router.post("/webhooks/razorpay")
async def razorpay_webhook(request: Request, db: Session = Depends(get_db),
                           x_razorpay_signature: str | None = Header(default=None),
                           x_razorpay_event_id: str | None = Header(default=None)):
    body = await request.body()
    secret = get_settings().razorpay_webhook_secret or ""
    if not verify_webhook_signature(body, x_razorpay_signature, secret):
        raise HTTPException(400, "bad signature")
    if not x_razorpay_event_id:
        raise HTTPException(400, "missing event id")
    outcome = subs.handle_webhook(db, x_razorpay_event_id, body)
    log.info("razorpay %s: %s", x_razorpay_event_id, outcome)
    return {"ok": True, "outcome": outcome}
