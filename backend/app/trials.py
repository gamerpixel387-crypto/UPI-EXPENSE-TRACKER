"""Remembers, after an account is deleted, that its phone number has had the Rs 1 trial.

Kept: an HMAC of the number and the date of the trial, with no link to the old account.
There are so few phone numbers that a plain hash could be reversed by trying them all,
so the key must stay out of the database (TRIAL_HASH_KEY).
"""

from __future__ import annotations

import hashlib
import hmac
import logging
from datetime import date, datetime, time, timedelta

from sqlalchemy import delete
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.config import get_settings
from app.models import UsedTrial
from app.timeutil import utcnow

log = logging.getLogger(__name__)

# Counted from the trial. Not for ever: mobile numbers are handed on to other people.
KEEP_FOR = timedelta(days=730)


def _oldest(now: datetime | None) -> date:
    return ((now or utcnow()) - KEEP_FOR).date()


def _hash(phone: str) -> str | None:
    key = get_settings().trial_hash_key
    return hmac.new(key.encode(), phone.encode(), hashlib.sha256).hexdigest() if key else None


def remember(db: Session, phone: str, used_at: datetime, now: datetime | None = None) -> None:
    """Call when deleting an account that has had the trial. Never stops the deletion."""
    phone_hash = _hash(phone)
    if phone_hash is None:
        log.error("TRIAL_HASH_KEY is not set: a deleted account can take the trial again")
        return
    if used_at.date() < _oldest(now):
        return
    db.merge(UsedTrial(phone_hash=phone_hash, used_on=used_at.date()))
    try:
        db.commit()
    except IntegrityError:
        db.rollback()  # a simultaneous request to delete the same account got there first


def last_used(db: Session, phone: str, now: datetime | None = None) -> datetime | None:
    """When a deleted account with this number had the trial, for a new account to start with."""
    phone_hash = _hash(phone)
    row = db.get(UsedTrial, phone_hash) if phone_hash else None
    return datetime.combine(row.used_on, time.min) if row and row.used_on >= _oldest(now) else None


def purge(db: Session, now: datetime | None = None) -> int:
    erased = db.execute(delete(UsedTrial).where(UsedTrial.used_on < _oldest(now))).rowcount
    db.commit()
    return erased
