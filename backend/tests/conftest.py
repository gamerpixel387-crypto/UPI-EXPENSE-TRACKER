import os
from datetime import datetime
from decimal import Decimal

os.environ.setdefault("DATABASE_URL", "sqlite://")
os.environ.setdefault("REDIS_URL", "")
os.environ["OTP_PROVIDER"] = "dev"
os.environ["TRIAL_HASH_KEY"] = "test-key-" * 5

import pytest

from app.config import Settings

# Never read the developer's own .env: tests must not depend on it or see real keys.
Settings.model_config["env_file"] = None

from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

from app import budgets
from app.db import Base, make_engine
from app.models import User

# 14 Dec 2026, 14:30 IST (09:00 UTC), a Monday.
NOW = datetime(2026, 12, 14, 9, 0, 0)


# Set this to run everything on PostgreSQL instead. Everything in it is deleted: use an empty database.
TEST_DATABASE_URL = os.environ.get("TEST_DATABASE_URL")


def _empty_postgres():
    eng = make_engine(TEST_DATABASE_URL)
    with eng.begin() as connection:
        connection.exec_driver_sql("DROP SCHEMA public CASCADE")
        connection.exec_driver_sql("CREATE SCHEMA public")
    return eng


@pytest.fixture()
def engine():
    eng = _empty_postgres() if TEST_DATABASE_URL else make_engine("sqlite://", poolclass=StaticPool)
    Base.metadata.create_all(eng)
    yield eng
    eng.dispose()


@pytest.fixture()
def sessions(tmp_path):
    """Makes sessions that each have their own connection, for tests of simultaneous requests."""
    eng = _empty_postgres() if TEST_DATABASE_URL else make_engine(
        f"sqlite:///{tmp_path / 'race.db'}", connect_args={"timeout": 30})
    Base.metadata.create_all(eng)
    yield sessionmaker(bind=eng, autoflush=False, expire_on_commit=False)
    eng.dispose()


@pytest.fixture()
def empty_engine(tmp_path):
    """A database with no tables at all, for the migration tests."""
    eng = _empty_postgres() if TEST_DATABASE_URL else make_engine(f"sqlite:///{tmp_path / 'empty.db'}")
    yield eng
    eng.dispose()


@pytest.fixture()
def db(engine):
    session = sessionmaker(bind=engine, autoflush=False, expire_on_commit=False)()
    yield session
    session.close()


@pytest.fixture()
def user(db):
    u = User(phone="+919876543210", monthly_income=Decimal("80000"))
    db.add(u)
    db.commit()
    return u


@pytest.fixture(autouse=True)
def _fresh_cache():
    budgets._cache = budgets.MemoryCache()
    yield
    budgets._cache = None
