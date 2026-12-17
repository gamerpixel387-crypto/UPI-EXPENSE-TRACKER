"""Deleting an account and signing up again must not earn another Rs 1 trial."""

import hashlib
from datetime import timedelta

import pytest
from pydantic import ValidationError
from sqlalchemy import select
from sqlalchemy.orm import sessionmaker

from app import auth, trials
from app.accounts import delete_account
from app.config import Settings, get_settings
from app.db import Base, make_engine
from app.models import UsedTrial, User
from app.payments import subscription as subs
from app.timeutil import utcnow
from tests.conftest import NOW
from tests.test_account_deletion import client, gateway  # noqa: F401
from tests.test_auth import bearer, sign_in
from tests.test_subscription import FakeGateway, event, plans, unix  # noqa: F401

PHONE = "+919123456789"


def approve(db, event_id="e1", sub_id="sub_1"):
    now = utcnow()
    return subs.handle_webhook(db, event_id, event("subscription.authenticated", sub_id=sub_id,
                                                   start_at=unix(now + timedelta(days=7))), now)


def sign_in_again(client, db):  # noqa: F811
    db.query(auth.OtpChallenge).delete()  # skip the resend wait
    db.expire_all()
    out = sign_in(client)
    assert out["is_new"] is True
    return bearer(out["token"])


def offered(client, headers):  # noqa: F811
    """What the app shows, and what checkout really charges. They must agree."""
    shown = client.get("/v1/subscription", headers=headers).json()["trial_available"]
    charged = client.post("/v1/subscription/checkout", headers=headers).json()["trial_amount_rupees"]
    assert shown == (charged == 1)
    return shown


def test_delete_and_sign_up_again_gets_no_second_trial(client, db, gateway):  # noqa: F811
    me = bearer(sign_in(client)["token"])
    assert offered(client, me) is True
    assert approve(db) == "pending_mandate -> trial"
    for round_ in range(3):  # however often they try
        assert client.delete("/v1/me", headers=me).status_code == 200
        me = sign_in_again(client, db)
        if round_ == 0:
            assert client.delete("/v1/me", headers=me).status_code == 200  # without even opening checkout
            me = sign_in_again(client, db)
        assert offered(client, me) is False


def test_deleting_right_after_paying_counts_too(client, db, gateway):  # noqa: F811
    """Razorpay has the approval, but its webhook has not reached us."""
    me = bearer(sign_in(client)["token"])
    client.post("/v1/subscription/checkout", headers=me)
    gateway.status = "authenticated"
    assert client.delete("/v1/me", headers=me).status_code == 200
    assert gateway.cancelled == [("sub_1", False)]
    assert offered(client, sign_in_again(client, db)) is False


def test_people_who_never_had_the_trial_leave_nothing_behind(client, db, gateway):  # noqa: F811
    gateway.status = "created"
    me = bearer(sign_in(client)["token"])
    client.post("/v1/subscription/checkout", headers=me)  # opened and left
    client.delete("/v1/me", headers=me)
    assert db.scalars(select(UsedTrial)).all() == []
    assert offered(client, sign_in_again(client, db)) is True


def test_other_numbers_are_unaffected(client, db, gateway):  # noqa: F811
    trials.remember(db, PHONE, utcnow())
    assert offered(client, bearer(sign_in(client, "9000000001")["token"])) is True


def test_what_is_kept_does_not_reveal_the_number(db, monkeypatch):
    trials.remember(db, PHONE, NOW, NOW)
    row = db.scalars(select(UsedTrial)).one()
    assert set(UsedTrial.__table__.columns.keys()) == {"phone_hash", "used_on"}
    assert row.used_on == NOW.date()  # the day only: an exact time could be matched to a payment
    plain = {hashlib.sha256(p.encode()).hexdigest() for p in (PHONE, PHONE[1:], PHONE[3:])}
    assert row.phone_hash not in plain and PHONE[3:] not in row.phone_hash
    monkeypatch.setattr(get_settings(), "trial_hash_key", "another-key-" * 4)
    assert trials.last_used(db, PHONE, NOW) is None  # useless without the key


def test_forgotten_two_years_after_the_trial(db):
    trials.remember(db, PHONE, NOW, NOW)
    almost, after = NOW + timedelta(days=730), NOW + timedelta(days=731)
    assert trials.purge(db, almost) == 0 and trials.last_used(db, PHONE, almost) is not None
    assert trials.last_used(db, PHONE, after) is None  # even if the daily clean-up has not run
    assert trials.purge(db, after) == 1
    trials.remember(db, PHONE, NOW, after)  # an old customer leaving: already too long ago
    assert db.scalars(select(UsedTrial)).all() == []


def test_two_simultaneous_deletions(tmp_path, monkeypatch):
    engine = make_engine(f"sqlite:///{tmp_path / 'race.db'}")
    Base.metadata.create_all(engine)
    make = sessionmaker(bind=engine, autoflush=False, expire_on_commit=False)
    with make() as one, make() as two:
        one.add(User(phone=PHONE, trial_used_at=utcnow()))
        one.commit()
        mine, theirs = one.scalars(select(User)).one(), two.scalars(select(User)).one()
        real_merge = one.merge

        def merge_after_the_other_request(row):
            real_merge(row)
            two.rollback()
            delete_account(two, theirs, FakeGateway)
        one.rollback()
        monkeypatch.setattr(one, "merge", merge_after_the_other_request)
        delete_account(one, mine, FakeGateway)
    with make() as check:
        assert check.scalars(select(User)).all() == []
        assert len(check.scalars(select(UsedTrial)).all()) == 1
    engine.dispose()


def test_without_a_key_no_trial_is_sold_but_deletion_still_works(client, db, gateway, monkeypatch, caplog):  # noqa: F811
    me = bearer(sign_in(client)["token"])
    db.scalars(select(User)).one().trial_used_at = utcnow()
    db.commit()
    monkeypatch.setattr(get_settings(), "trial_hash_key", None)
    r = client.post("/v1/subscription/checkout", headers=me)
    assert r.status_code == 409 and gateway.created == []
    assert client.delete("/v1/me", headers=me).status_code == 200
    assert db.scalars(select(User)).all() == [] and "TRIAL_HASH_KEY is not set" in caplog.text


def test_short_keys_are_refused_without_printing_them():
    with pytest.raises(ValidationError) as err:
        Settings(trial_hash_key="hunter2")
    assert "at least 32" in str(err.value) and "hunter2" not in str(err.value)
    assert not Settings(trial_hash_key="").trial_hash_key  # left blank in .env


def test_the_web_page_says_what_is_kept(client):  # noqa: F811
    page = client.get("/delete-account").text
    assert "₹1 trial" in page and "two years after the trial" in page
