from fastapi import Depends, HTTPException, status
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer
from sqlalchemy.orm import Session

from app.auth import account_was_deleted, user_for_token
from app.db import get_db
from app.models import User
from app.payments.subscription import has_premium

_bearer = HTTPBearer(auto_error=False, description="Session token from /v1/auth/otp/verify")


def session_token(creds: HTTPAuthorizationCredentials | None = Depends(_bearer)) -> str:
    if creds is None:
        raise HTTPException(status.HTTP_401_UNAUTHORIZED, "Please sign in.",
                            headers={"WWW-Authenticate": "Bearer"})
    return creds.credentials


def current_user(db: Session = Depends(get_db), token: str = Depends(session_token)) -> User:
    """The signed-in user. Every route that touches user data depends on this."""
    user = user_for_token(db, token)
    if user is None:
        if account_was_deleted(db, token):
            # Not 401: the app then erases its own copy of the data as well.
            raise HTTPException(status.HTTP_410_GONE, "This account was deleted.")
        raise HTTPException(status.HTTP_401_UNAUTHORIZED, "Please sign in again.",
                            headers={"WWW-Authenticate": "Bearer"})
    return user


def premium_user(user: User = Depends(current_user)) -> User:
    if not has_premium(user):
        raise HTTPException(status.HTTP_402_PAYMENT_REQUIRED, "premium feature")
    return user
