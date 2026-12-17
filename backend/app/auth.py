"""Phone sign-in: one-time codes by SMS, then a session token.

Codes: 6 random digits, valid 5 minutes, 5 guesses, only the latest one counts.
Stored as a salted scrypt hash, so a copied database cannot be brute-forced
within a code's lifetime. Requests are limited per phone and per IP address,
which also caps the SMS bill if someone abuses the endpoint.

Sessions: an opaque 256-bit token, stored hashed. Every request loads the user
from the database anyway, so a JWT would save nothing, and a stored session can
be revoked at once when the user signs out or loses the phone.

Lost answers: a request that is sent again carries the same ``client_id``, which is
random and known only to that phone. It gets the same answer, not "wrong code".
"""

from __future__ import annotations

import hashlib
import hmac
import ipaddress
import logging
import re
import secrets
from datetime import datetime, timedelta
from typing import Protocol

from sqlalchemy import delete, func, select, update
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app import trials
from app.config import get_settings
from app.models import DeletedSession, OtpChallenge, User, UserSession
from app.timeutil import utcnow

log = logging.getLogger(__name__)

CODE_TTL = timedelta(minutes=5)
RESEND_AFTER = timedelta(seconds=30)
MAX_ATTEMPTS = 5
MAX_PER_PHONE_HOUR = 5
MAX_PER_PHONE_DAY = 10
MAX_PER_IP_HOUR = 60  # mobile networks put many people behind one address
SESSION_TTL = timedelta(days=90)  # since last use
SESSION_TOUCH_EVERY = timedelta(days=1)

# Indian mobile numbers only: the app is UPI-only, and this blocks costly foreign SMS.
_PHONE = re.compile(r"^(?:\+91|91|0)?([6-9]\d{9})$")


class AuthError(Exception):
    def __init__(self, status: int, message: str, retry_after: int | None = None) -> None:
        super().__init__(message)
        self.status, self.message, self.retry_after = status, message, retry_after


# ---------------------------------------------------------------- sending


class CodeSender(Protocol):
    def send(self, phone: str, code: str) -> None: ...


class DevSender:
    """No SMS: the code goes to the server log. See also ``_is_local`` in app/auth_api.py."""

    def send(self, phone: str, code: str) -> None:
        log.warning("TEST MODE: sign-in code for %s is %s", phone, code)


def get_sender() -> CodeSender | None:
    """The configured SMS provider. None (the default) means nobody can sign in."""
    return DevSender() if get_settings().otp_provider == "dev" else None


# ------------------------------------------------------------------ codes


def normalise_phone(raw: str) -> str:
    m = _PHONE.match(re.sub(r"[\s\-()]", "", raw))
    if not m:
        raise AuthError(422, "Enter a valid 10-digit Indian mobile number.")
    return f"+91{m.group(1)}"


def _hash_code(code: str, salt: str) -> str:
    return hashlib.scrypt(code.encode(), salt=bytes.fromhex(salt), n=2**14, r=8, p=1).hex()


def _ip_bucket(ip: str) -> str:
    """IPv6 users get a whole /64 each, so limit that rather than one address of it."""
    try:
        addr = ipaddress.ip_address(ip)
    except ValueError:
        return ip[:45]
    if addr.version == 4:
        return str(addr)
    return str(ipaddress.ip_network((addr, 64), strict=False).network_address)


def _check_limits(db: Session, phone: str, ip: str, now: datetime, own_id: int = 0) -> None:
    def count(column, value, window: timedelta) -> int:
        return db.scalar(select(func.count(OtpChallenge.id)).where(
            column == value, OtpChallenge.created_at > now - window, OtpChallenge.id != own_id)) or 0

    last = db.scalar(select(func.max(OtpChallenge.created_at)).where(
        OtpChallenge.phone == phone, OtpChallenge.id != own_id))
    if last and now - last < RESEND_AFTER:
        wait = int((RESEND_AFTER - (now - last)).total_seconds()) + 1
        raise AuthError(429, f"Wait {wait} seconds before asking for another code.", wait)
    if count(OtpChallenge.phone, phone, timedelta(days=1)) >= MAX_PER_PHONE_DAY:
        raise AuthError(429, "Too many codes today. Try again tomorrow.", 86_400)
    if (count(OtpChallenge.phone, phone, timedelta(hours=1)) >= MAX_PER_PHONE_HOUR
            or count(OtpChallenge.ip, ip, timedelta(hours=1)) >= MAX_PER_IP_HOUR):
        raise AuthError(429, "Too many codes. Try again in an hour.", 3_600)


def purge_codes(db: Session, now: datetime | None = None) -> int:
    """Erase codes too old to count towards any limit, with their phone numbers and addresses."""
    now = now or utcnow()
    erased = db.execute(delete(OtpChallenge).where(OtpChallenge.created_at < now - timedelta(days=1))).rowcount
    db.commit()
    return erased


def _latest(db: Session, phone: str) -> OtpChallenge | None:
    return db.scalar(select(OtpChallenge).where(OtpChallenge.phone == phone)
                     .order_by(OtpChallenge.id.desc()).limit(1))


def request_code(db: Session, phone: str, ip: str, sender: CodeSender | None,
                 now: datetime | None = None, client_id: str | None = None) -> str | None:
    """Create and send a code. Says nothing about whether the number has an account.

    Returns None if this very request has already sent one.
    """
    if sender is None:
        raise AuthError(503, "Sign-in isn't available yet.")
    now = now or utcnow()
    last = _latest(db, phone)
    if client_id and last and last.request_id == client_id and last.consumed_at is None and last.expires_at > now:
        return None
    ip = _ip_bucket(ip)
    _check_limits(db, phone, ip, now)
    purge_codes(db, now)

    code = f"{secrets.randbelow(1_000_000):06d}"
    salt = secrets.token_hex(16)
    challenge = OtpChallenge(phone=phone, ip=ip, salt=salt, code_hash=_hash_code(code, salt),
                             expires_at=now + CODE_TTL, created_at=now, request_id=client_id)
    db.add(challenge)
    db.commit()
    try:
        # Again, now that simultaneous requests can see each other: none of them may
        # slip past the limits together.
        _check_limits(db, phone, ip, now, own_id=challenge.id)
    except AuthError:
        db.delete(challenge)
        db.commit()
        raise
    try:
        sender.send(phone, code)
    except Exception as exc:  # any provider failure: the code is useless, so let them retry now
        log.error("could not send a sign-in code: %r", exc)
        db.delete(challenge)
        db.commit()
        raise AuthError(503, "We couldn't send the code. Try again.") from None
    return code


def _accepted_before(db: Session, ch: OtpChallenge, code: str, client_id: str | None) -> bool:
    """This code was accepted from this same attempt, and only the answer got lost."""
    db.refresh(ch)
    return bool(client_id and ch.consumed_at and ch.verify_id
                and hmac.compare_digest(ch.verify_id, client_id)
                and hmac.compare_digest(_hash_code(code, ch.salt), ch.code_hash))


def verify_code(db: Session, phone: str, code: str, now: datetime | None = None,
                client_id: str | None = None) -> OtpChallenge:
    """Raises unless ``code`` is the latest unused code for ``phone``."""
    now = now or utcnow()
    wrong = AuthError(401, "That code is wrong or has expired.")
    ch = _latest(db, phone)
    if ch is None or ch.expires_at <= now:
        raise wrong
    if ch.consumed_at is not None:
        if _accepted_before(db, ch, code, client_id):
            return ch
        raise wrong

    # Count the guess before checking it, in one statement: parallel requests cannot
    # get more than MAX_ATTEMPTS tries between them.
    counted = db.execute(update(OtpChallenge).where(
        OtpChallenge.id == ch.id, OtpChallenge.attempts < MAX_ATTEMPTS,
    ).values(attempts=OtpChallenge.attempts + 1).execution_options(synchronize_session=False)).rowcount
    db.commit()
    if not counted:
        if _accepted_before(db, ch, code, client_id):  # by the same request, still in progress
            return ch
        raise AuthError(401, "Too many wrong tries. Ask for a new code.")
    if not hmac.compare_digest(_hash_code(code, ch.salt), ch.code_hash):
        raise wrong

    used = db.execute(update(OtpChallenge).where(
        OtpChallenge.id == ch.id, OtpChallenge.consumed_at.is_(None),
    ).values(consumed_at=now, verify_id=client_id).execution_options(synchronize_session=False)).rowcount
    db.commit()
    if not used and not _accepted_before(db, ch, code, client_id):
        raise wrong  # the code was accepted by somebody else's simultaneous request
    return ch


def get_or_create_user(db: Session, phone: str) -> tuple[User, bool]:
    find = select(User).where(User.phone == phone)
    user = db.scalar(find)
    if user is not None:
        return user, False
    user = User(phone=phone, trial_used_at=trials.last_used(db, phone))
    db.add(user)
    try:
        db.commit()
    except IntegrityError:
        db.rollback()
        return db.scalars(find).one(), False
    return user, True


# --------------------------------------------------------------- sessions


def _hash_token(token: str) -> str:
    return hashlib.sha256(token.encode()).hexdigest()


def create_session(db: Session, user: User, now: datetime | None = None) -> str:
    now = now or utcnow()
    token = secrets.token_urlsafe(32)
    db.execute(delete(UserSession).where(UserSession.user_id == user.id, UserSession.expires_at <= now))
    db.add(UserSession(user_id=user.id, token_hash=_hash_token(token), created_at=now,
                       last_used_at=now, expires_at=now + SESSION_TTL))
    db.commit()
    return token


def user_for_token(db: Session, token: str, now: datetime | None = None) -> User | None:
    now = now or utcnow()
    session = db.scalar(select(UserSession).where(UserSession.token_hash == _hash_token(token)))
    if session is None or session.expires_at <= now:
        return None
    if now - session.last_used_at >= SESSION_TOUCH_EVERY:
        session.last_used_at, session.expires_at = now, now + SESSION_TTL
        db.commit()
    return db.get(User, session.user_id)


def account_was_deleted(db: Session, token: str, now: datetime | None = None) -> bool:
    """This device was signed in to an account that has since been deleted."""
    gone = db.get(DeletedSession, _hash_token(token))
    return gone is not None and gone.expires_at > (now or utcnow())


def purge_deleted_sessions(db: Session, now: datetime | None = None) -> int:
    erased = db.execute(delete(DeletedSession).where(DeletedSession.expires_at <= (now or utcnow()))).rowcount
    db.commit()
    return erased


def end_session(db: Session, token: str) -> None:
    db.execute(delete(UserSession).where(UserSession.token_hash == _hash_token(token)))
    db.commit()


def end_all_sessions(db: Session, user: User) -> None:
    db.execute(delete(UserSession).where(UserSession.user_id == user.id))
    db.commit()
