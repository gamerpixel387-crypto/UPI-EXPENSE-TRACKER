"""Deleting an account, for good.

AutoPay is stopped first: once our record is gone, nothing here could find the
subscription to cancel it. If Razorpay can't confirm, nothing is deleted.

Devices that were signed in are remembered by the hash of their token. They are told
that the account is gone, not just "signed out", and then erase their own copy. It also
answers a request to delete that is sent again because the first answer got lost.
"""

from __future__ import annotations

from collections.abc import Callable

from sqlalchemy import delete, insert, select, update
from sqlalchemy.orm import Session

from app import budgets, trials
from app.locking import lock_user
from app.models import DeletedSession, User, UserSession, WebhookEvent
from app.payments.razorpay import SubscriptionGateway
from app.payments.subscription import stop_charges
from app.timeutil import utcnow


def delete_account(db: Session, user: User, get_gateway: Callable[[], SubscriptionGateway]) -> None:
    """Erase the user and everything that belongs to them.

    Kept: webhook ids without the user (so a repeated webhook is still recognised),
    recent sign-in codes, which limit abuse and are erased after a day, a keyed hash of
    the number if it has had the Rs 1 trial (app/trials.py), and the token hashes above.
    """
    user_id, phone, trial_used_at = user.id, user.phone, user.trial_used_at
    # "cancelled" means Razorpay already agreed to make no more charges.
    if user.autopay_mandate_id and user.subscription_status != "cancelled":
        approved = stop_charges(get_gateway(), user.autopay_mandate_id)
        if approved and trial_used_at is None:
            trial_used_at = utcnow()  # paid, but the webhook isn't here yet
    if trial_used_at:
        trials.remember(db, phone, trial_used_at)
    if not lock_user(db, user_id):  # a simultaneous request has just deleted the account
        db.rollback()
        return
    db.execute(insert(DeletedSession).from_select(
        ["token_hash", "expires_at"],
        select(UserSession.token_hash, UserSession.expires_at)
        .where(UserSession.user_id == user_id, UserSession.expires_at > utcnow())))
    db.execute(update(WebhookEvent).where(WebhookEvent.user_id == user_id).values(user_id=None))
    db.execute(delete(User).where(User.id == user_id))  # the rest goes by ON DELETE CASCADE
    db.commit()
    budgets.get_cache().invalidate_user(user_id)
