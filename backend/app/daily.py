"""Daily clean-up: ``python -m app.daily``. Run it once a day with cron or the host's scheduler."""

from __future__ import annotations

from app import trials
from app.auth import purge_codes, purge_deleted_sessions
from app.db import SessionLocal
from app.payments.subscription import expire_lapsed

if __name__ == "__main__":
    with SessionLocal() as db:
        print(f"old sign-in codes erased: {purge_codes(db)}, old trial records erased: {trials.purge(db)}, "
              f"expired marks of deleted accounts erased: {purge_deleted_sessions(db)}, "
              f"lapsed subscriptions ended: {expire_lapsed(db)}")
