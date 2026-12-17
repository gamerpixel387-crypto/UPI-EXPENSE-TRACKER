from sqlalchemy import update
from sqlalchemy.orm import Session

from app.models import User


def lock_user(db: Session, user_id: int) -> bool:
    """Make other requests that lock this user wait until we commit. False if the user is gone.

    An UPDATE that changes nothing locks the user's row on PostgreSQL, the file on SQLite.
    """
    return db.execute(update(User).where(User.id == user_id).values(phone=User.phone)
                      .execution_options(synchronize_session=False)).rowcount == 1
