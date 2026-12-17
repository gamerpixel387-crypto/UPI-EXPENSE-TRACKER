"""Sign-in routes. The rules are in app/auth.py."""

from __future__ import annotations

import ipaddress
from typing import Any

from fastapi import APIRouter, Depends, HTTPException, Request
from sqlalchemy.orm import Session

from app import auth
from app.db import get_db
from app.deps import current_user, session_token
from app.models import User
from app.schemas import OtpRequest, OtpVerify

router = APIRouter(prefix="/auth")


def _http(exc: auth.AuthError) -> HTTPException:
    headers = {"Retry-After": str(exc.retry_after)} if exc.retry_after else None
    return HTTPException(exc.status, exc.message, headers=headers)


def _is_local(request: Request) -> bool:
    """A direct request from this computer (or a phone linked to it by USB), not through a proxy."""
    proxied = any(h in request.headers for h in ("x-forwarded-for", "forwarded", "x-real-ip", "via"))
    try:
        return not proxied and ipaddress.ip_address(request.client.host).is_loopback
    except (AttributeError, ValueError):
        return False


@router.post("/otp/request")
def request_otp(body: OtpRequest, request: Request, db: Session = Depends(get_db)) -> dict[str, Any]:
    sender = auth.get_sender()
    # Behind a proxy, set uvicorn's --forwarded-allow-ips so this is the caller's address.
    ip = request.client.host if request.client else "unknown"
    try:
        code = auth.request_code(db, auth.normalise_phone(body.phone), ip, sender, client_id=body.client_id)
    except auth.AuthError as exc:
        raise _http(exc) from None
    return {
        "expires_in": int(auth.CODE_TTL.total_seconds()),
        "resend_after": int(auth.RESEND_AFTER.total_seconds()),
        **({"test_code": code} if code and isinstance(sender, auth.DevSender) and _is_local(request) else {}),
    }


@router.post("/otp/verify")
def verify_otp(body: OtpVerify, db: Session = Depends(get_db)) -> dict[str, Any]:
    try:
        phone = auth.normalise_phone(body.phone)
        challenge = auth.verify_code(db, phone, body.code, client_id=body.client_id)
    except auth.AuthError as exc:
        raise _http(exc) from None
    user, is_new = auth.get_or_create_user(db, phone)
    # Also when this code made the account a moment ago and the answer got lost.
    is_new = is_new or user.created_at >= challenge.created_at
    return {"token": auth.create_session(db, user), "user_id": user.id, "is_new": is_new}


@router.post("/logout")
def logout(db: Session = Depends(get_db), token: str = Depends(session_token)) -> dict[str, bool]:
    auth.end_session(db, token)
    return {"ok": True}


@router.post("/logout-all")
def logout_all(user: User = Depends(current_user), db: Session = Depends(get_db)) -> dict[str, bool]:
    """Sign out every device, for a lost or stolen phone."""
    auth.end_all_sessions(db, user)
    return {"ok": True}
