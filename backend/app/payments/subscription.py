"""Subscription state machine driven by Razorpay webhooks.

    none -> pending_mandate --(authenticated, Rs 1 paid)--> trial
    trial / past_due / pending_mandate --(charged, Rs 99)--> active
    active / trial --(pending: renewal failed, retrying)--> past_due
    past_due / active / trial --(halted: retries exhausted)--> expired
    any live state --(cancelled)--> cancelled (access until period/trial end) -> expired
    any --(completed)--> expired

Webhooks can arrive twice or out of order. Each event id is processed once
(``webhook_events`` has a unique key on it), and an event that is not a legal
move from the current state is recorded and ignored rather than applied.
"""

from __future__ import annotations

import json
import logging
from datetime import datetime, timedelta, timezone
from typing import Any

import httpx
from sqlalchemy import select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.config import get_settings
from app.models import User, WebhookEvent
from app.payments.razorpay import SubscriptionGateway
from app.timeutil import utcnow

log = logging.getLogger(__name__)

LIVE = {"pending_mandate", "trial", "active", "past_due"}

TRANSITIONS: dict[str, tuple[set[str], str]] = {
    "subscription.authenticated": ({"none", "pending_mandate", "expired"}, "trial"),
    "subscription.charged": ({"pending_mandate", "trial", "active", "past_due", "expired"}, "active"),
    "subscription.activated": ({"pending_mandate", "past_due"}, "active"),
    "subscription.pending": ({"active", "trial"}, "past_due"),
    "subscription.halted": ({"active", "trial", "past_due"}, "expired"),
    "subscription.cancelled": (LIVE, "cancelled"),
    "subscription.completed": (LIVE | {"cancelled"}, "expired"),
}


class SubscriptionError(Exception):
    pass


class PaymentsUnavailable(Exception):
    """Razorpay could not confirm that a subscription has ended."""


# Razorpay's own end states. "halted" is not one: it can start charging again.
_ENDED = {"cancelled", "completed", "expired"}
_APPROVED = {"authenticated", "active"}


def _razorpay_status(gateway: SubscriptionGateway, subscription_id: str) -> str:
    try:
        return gateway.subscription_status(subscription_id)
    except httpx.HTTPError as exc:
        log.error("could not look up subscription %s: %r", subscription_id, exc)
        raise PaymentsUnavailable from exc


def stop_charges(gateway: SubscriptionGateway, subscription_id: str) -> bool:
    """End a subscription now, whatever our own record says, so it is never debited again.

    Returns whether the person had approved it.
    """
    status = _razorpay_status(gateway, subscription_id)
    if status in _ENDED:
        return False
    try:
        gateway.cancel_subscription(subscription_id, at_cycle_end=False)
    except httpx.HTTPError as exc:
        if status == "created" and isinstance(exc, httpx.HTTPStatusError):
            # Never approved in a UPI app, so there is no mandate to debit.
            log.warning("could not cancel unapproved subscription %s", subscription_id)
            return False
        log.error("could not stop subscription %s: %r", subscription_id, exc)
        raise PaymentsUnavailable from exc
    return status in _APPROVED


def _from_unix(ts: Any) -> datetime | None:
    if not ts:
        return None
    return datetime.fromtimestamp(int(ts), tz=timezone.utc).replace(tzinfo=None)


def has_premium(user: User, now: datetime | None = None) -> bool:
    now = now or utcnow()
    status = user.subscription_status
    grace = timedelta(days=get_settings().past_due_grace_days)
    if status == "trial":
        # The first Rs 99 AutoPay debit lands at or just after trial end; do not
        # cut access while its webhook is in flight.
        return user.trial_end_date is not None and now < user.trial_end_date + grace
    if status == "active":
        return True
    if status == "past_due":
        # Razorpay retries failed AutoPay debits; keep access for a short grace period.
        end = user.current_period_end or user.trial_end_date
        return end is not None and now < end + grace
    if status == "cancelled":
        return user.access_until is not None and now < user.access_until
    return False


def start_trial_checkout(db: Session, user: User, gateway: SubscriptionGateway,
                         plan: str = "monthly", now: datetime | None = None) -> dict[str, Any]:
    """Create the Razorpay subscription; the app opens Checkout with its id.

    The Rs 1 trial is once per user. After that, the plan price is charged straight away.
    """
    s = get_settings()
    now = now or utcnow()
    if has_premium(user, now):
        # Also after cancelling: a new plan would start charging for days already paid for.
        raise SubscriptionError("You already have Premium.")
    if user.trial_used_at:
        trial_days, trial_amount = 0, 0
    else:
        trial_days, trial_amount = s.trial_days, s.trial_amount_paise
    plan_id = s.razorpay_yearly_plan_id if plan == "yearly" else s.razorpay_monthly_plan_id
    if not plan_id:
        raise SubscriptionError("plan not configured")
    if not s.trial_hash_key:
        log.error("TRIAL_HASH_KEY is not set")
        raise SubscriptionError("payments not configured")

    if (user.subscription_status == "pending_mandate" and user.autopay_mandate_id
            and _razorpay_status(gateway, user.autopay_mandate_id) in _APPROVED):
        # Paid, but the webhook isn't here yet. Starting over would charge them twice.
        raise SubscriptionError("Your payment went through. Premium will switch on in a moment.")
    if user.autopay_mandate_id and user.subscription_status != "cancelled":
        # We keep one subscription id per user. End the old one before replacing it,
        # or it could keep charging with nothing here pointing to it.
        stop_charges(gateway, user.autopay_mandate_id)

    start_at = now + timedelta(days=trial_days, minutes=0 if trial_days else 5)
    sub = gateway.create_subscription(
        plan_id=plan_id,
        start_at=int(start_at.replace(tzinfo=timezone.utc).timestamp()),
        total_count=10 if plan == "yearly" else 120,
        trial_amount_paise=trial_amount or 0,
        notes={"user_id": str(user.id), "plan": plan},
    )
    user.autopay_mandate_id = sub["id"]
    user.subscription_status = "pending_mandate"
    user.trial_end_date = start_at if trial_days else None
    db.commit()
    return {
        "subscription_id": sub["id"],
        "key_id": s.razorpay_key_id,
        "trial_amount_rupees": trial_amount / 100 if trial_amount else 0,
        "renews_at": start_at.isoformat() + "Z",
        "plan": plan,
    }


def _find_user(db: Session, sub_entity: dict[str, Any]) -> User | None:
    sub_id = sub_entity.get("id")
    user = db.scalar(select(User).where(User.autopay_mandate_id == sub_id)) if sub_id else None
    if user is None:
        uid = (sub_entity.get("notes") or {}).get("user_id")
        if uid and str(uid).isdigit():
            user = db.get(User, int(uid))
            if user is not None and user.autopay_mandate_id not in (None, sub_id):
                return None  # notes point at a user who now has a different subscription
    return user


def apply_event(user: User, event: str, payload: dict[str, Any],
                now: datetime | None = None) -> str:
    """Apply one webhook to a user. Returns a short outcome string for the audit log."""
    s = get_settings()
    now = now or utcnow()
    if event not in TRANSITIONS:
        return f"ignored: unhandled event {event}"
    allowed_from, target = TRANSITIONS[event]
    current = user.subscription_status
    sub = (payload.get("subscription") or {}).get("entity") or {}
    payment = (payload.get("payment") or {}).get("entity") or {}

    # The Rs 1 authorisation can surface as a 'charged' event; it is not a renewal.
    if event == "subscription.charged" and payment.get("amount") is not None \
            and int(payment["amount"]) <= s.trial_amount_paise and current in {"pending_mandate", "trial"}:
        event, target, allowed_from = "subscription.authenticated", "trial", {"pending_mandate", "trial"}
        if current == "trial":
            return "noop: trial authorisation already recorded"

    if current not in allowed_from:
        return f"ignored: {event} not valid from {current}"

    if target == "trial":
        start = _from_unix(sub.get("start_at"))
        user.trial_end_date = start or user.trial_end_date or now + timedelta(days=s.trial_days)
    elif target == "active":
        user.current_period_end = _from_unix(sub.get("current_end")) or user.current_period_end
        user.access_until = None
    elif target == "cancelled":
        user.access_until = (user.trial_end_date if current == "trial"
                             else user.current_period_end) or now
    elif target == "expired":
        user.access_until = None

    if target in {"trial", "active"} and user.trial_used_at is None:
        # Set by a real approval, not by opening a checkout and leaving.
        user.trial_used_at = now
    user.subscription_status = target
    return f"{current} -> {target}"


def handle_webhook(db: Session, event_id: str, body: bytes, now: datetime | None = None) -> str:
    data = json.loads(body)
    event = data.get("event", "")
    payload = data.get("payload") or {}
    sub_entity = (payload.get("subscription") or {}).get("entity") or {}

    if db.scalar(select(WebhookEvent).where(WebhookEvent.event_id == event_id)):
        return "duplicate"

    user = _find_user(db, sub_entity)
    if user is not None and user.autopay_mandate_id is None and sub_entity.get("id"):
        user.autopay_mandate_id = sub_entity["id"]
    outcome = apply_event(user, event, payload, now) if user else "ignored: unknown subscription"
    if user is None and event in {"subscription.authenticated", "subscription.charged"}:
        log.error("subscription %s can be charged but has no account: cancel it in the Razorpay "
                  "dashboard", sub_entity.get("id"))
    db.add(WebhookEvent(event_id=event_id, event_type=event,
                        user_id=user.id if user else None, outcome=outcome[:120]))
    try:
        db.commit()
    except IntegrityError:
        db.rollback()  # the same event id raced in on another worker
        return "duplicate"
    return outcome


def _stop_at_cycle_end(gateway: SubscriptionGateway, subscription_id: str) -> None:
    try:
        gateway.cancel_subscription(subscription_id, at_cycle_end=True)
    except httpx.HTTPError as exc:
        if _razorpay_status(gateway, subscription_id) not in _ENDED:
            log.error("could not cancel subscription %s: %r", subscription_id, exc)
            raise PaymentsUnavailable from exc


def cancel(db: Session, user: User, gateway: SubscriptionGateway,
           now: datetime | None = None) -> dict[str, Any]:
    """One-tap cancel. During the trial the mandate is cancelled immediately, so
    the Rs 99 is never charged; afterwards it stops at the end of the paid cycle."""
    now = now or utcnow()
    if user.subscription_status != "cancelled":  # else the answer to the first tap got lost
        if user.subscription_status not in LIVE or not user.autopay_mandate_id:
            raise SubscriptionError("no active subscription")
        previous = user.subscription_status
        if previous in {"trial", "pending_mandate"}:
            stop_charges(gateway, user.autopay_mandate_id)
        else:
            _stop_at_cycle_end(gateway, user.autopay_mandate_id)
        user.subscription_status = "cancelled"
        user.access_until = (user.trial_end_date if previous == "trial"
                             else user.current_period_end if previous != "pending_mandate"
                             else now)
        db.commit()
    return {"status": "cancelled", "access_until": (user.access_until.isoformat() + "Z")
            if user.access_until else None}


def expire_lapsed(db: Session, now: datetime | None = None) -> int:
    """Periodic job: move users whose access has run out to 'expired'."""
    now = now or utcnow()
    count = 0
    for user in db.scalars(select(User).where(User.subscription_status.in_(
            ["trial", "cancelled", "past_due"]))):
        if not has_premium(user, now):
            user.subscription_status = "expired"
            user.access_until = None
            count += 1
    db.commit()
    return count
