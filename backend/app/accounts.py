"""Deleting an account, for good.

AutoPay is stopped first: once our record is gone, nothing here could find the
subscription to cancel it. If Razorpay can't confirm, nothing is deleted.
"""

from __future__ import annotations

from collections.abc import Callable

from sqlalchemy import delete, update
from sqlalchemy.orm import Session

from app import budgets
from app.models import User, WebhookEvent
from app.payments.razorpay import SubscriptionGateway
from app.payments.subscription import stop_charges


def delete_account(db: Session, user: User, get_gateway: Callable[[], SubscriptionGateway]) -> None:
    """Erase the user and everything that belongs to them.

    Kept: webhook ids without the user (so a repeated webhook is still recognised),
    and recent sign-in codes, which limit abuse and are erased after a day.
    """
    # "cancelled" means Razorpay already agreed to make no more charges.
    if user.autopay_mandate_id and user.subscription_status != "cancelled":
        stop_charges(get_gateway(), user.autopay_mandate_id)
    user_id = user.id
    db.execute(update(WebhookEvent).where(WebhookEvent.user_id == user_id).values(user_id=None))
    db.execute(delete(User).where(User.id == user_id))  # the rest goes by ON DELETE CASCADE
    db.commit()
    budgets.get_cache().invalidate_user(user_id)
