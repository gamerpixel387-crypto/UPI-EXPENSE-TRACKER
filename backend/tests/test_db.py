import threading

import pytest
from sqlalchemy import select
from sqlalchemy.exc import IntegrityError

from app.budgets import upsert_budget
from app.db import make_engine
from app.models import Budget, User


@pytest.mark.parametrize("scheme", ["postgres", "postgresql", "postgresql+psycopg"])
def test_every_way_hosts_write_the_address(scheme):
    engine = make_engine(f"{scheme}://u:p%40ss@db.example.com:5432/app?sslmode=require")
    assert engine.driver == "psycopg" and engine.url.password == "p@ss"
    assert engine.url.query["sslmode"] == "require"


@pytest.mark.parametrize("category", [None, "Groceries"])
def test_the_database_refuses_a_second_copy_of_a_limit(db, user, category):
    db.add_all(Budget(user_id=user.id, period="DAILY", category=category, limit_amount=n) for n in (100, 200))
    with pytest.raises(IntegrityError):
        db.commit()
    db.rollback()


def test_overall_and_category_limits_live_side_by_side(db, user):
    for period in ("DAILY", "WEEKLY"):
        for category in (None, "Groceries", "Shopping/Impulse"):
            upsert_budget(db, user.id, period, 500, category, 80)
    assert len(db.scalars(select(Budget)).all()) == 6


def test_double_tap_on_save_keeps_one_limit(sessions):
    with sessions() as s:
        s.add(User(phone="+919123456789"))
        s.commit()
        user_id = s.scalar(select(User.id))
    gate, errors = threading.Barrier(6), []

    def save(amount):
        with sessions() as s:
            real = s.commit

            def commit_together():  # everyone has looked and found no limit yet
                s.commit = real
                gate.wait(20)
                real()
            s.commit = commit_together
            try:
                upsert_budget(s, user_id, "DAILY", amount, None, 80)
            except Exception as exc:
                errors.append(exc)

    threads = [threading.Thread(target=save, args=(100 * n,)) for n in range(1, 7)]
    [t.start() for t in threads]
    [t.join() for t in threads]
    assert errors == []
    with sessions() as s:
        assert len(s.scalars(select(Budget)).all()) == 1
