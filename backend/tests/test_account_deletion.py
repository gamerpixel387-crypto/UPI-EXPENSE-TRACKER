import base64
import hashlib
import json
import re
import threading
from datetime import timedelta

import httpx
import pytest
from fastapi.testclient import TestClient
from sqlalchemy import func, select

from app import api, auth, budgets
from app.accounts import delete_account
from app.db import Base, get_db
from app.main import app
from app.models import (
    AssistantUsage,
    Budget,
    DeletedSession,
    LoanOrDue,
    PaymentReport,
    Transaction,
    User,
    UserSession,
    WebhookEvent,
)
from app.payments import subscription as subs
from app.payments.razorpay import RazorpayGateway
from app.timeutil import utcnow
from tests.conftest import NOW
from tests.test_auth import bearer, sign_in
from tests.test_subscription import FakeGateway, plans  # noqa: F401


@pytest.fixture()
def client(db):
    app.dependency_overrides[get_db] = lambda: db
    yield TestClient(app, client=("127.0.0.1", 50000))
    app.dependency_overrides.clear()


@pytest.fixture()
def gateway(monkeypatch):
    gw = FakeGateway()
    monkeypatch.setattr(api, "_gateway", lambda: gw)
    return gw


def refused(status=400):
    request = httpx.Request("POST", "https://api.razorpay.com/v1/x")
    return httpx.HTTPStatusError("refused", request=request, response=httpx.Response(status, request=request))


USER_TABLES = {t.name for t in Base.metadata.tables.values()
               if any(fk.column.table.name == "users" for fk in t.foreign_keys)}


def fill_everything(db, user):
    """One row in every table that points at a user."""
    rows = [
        Transaction(user_id=user.id, amount=10, type="DEBIT", source="MANUAL", timestamp=NOW),
        Budget(user_id=user.id, period="DAILY", limit_amount=500),
        LoanOrDue(user_id=user.id, loan_type="CAR", name="Car", emi_amount=100, due_day_of_month=5),
        AssistantUsage(user_id=user.id, ist_date=NOW.date(), count=2),
        WebhookEvent(event_id=f"evt_{user.id}", event_type="subscription.charged", user_id=user.id, outcome="x"),
    ]
    db.add_all(rows)
    db.flush()
    rows.append(PaymentReport(user_id=user.id, client_id="phone-made-this-1", transaction_id=rows[0].id))
    db.add(rows[-1])
    db.commit()
    token = auth.create_session(db, user)
    # A new table with user data must be added here, which proves it is erased too.
    assert {r.__tablename__ for r in rows} | {UserSession.__tablename__} == USER_TABLES
    return token


def counts(db, user_id):
    return {t: db.scalar(select(func.count()).select_from(Base.metadata.tables[t])
                         .where(Base.metadata.tables[t].c.user_id == user_id)) for t in USER_TABLES}


def test_everything_goes_and_nobody_else_is_touched(client, db, user):
    other = User(phone="+919000000000")
    db.add(other)
    db.commit()
    token, other_token = fill_everything(db, user), fill_everything(db, other)
    second_phone = auth.create_session(db, user)

    r = client.delete("/v1/me", headers=bearer(token))
    assert r.status_code == 200 and r.json() == {"ok": True}

    assert set(counts(db, user.id).values()) == {0}
    assert db.scalar(select(func.count(User.id)).where(User.id == user.id)) == 0
    assert set(counts(db, other.id).values()) == {1}
    for t in (token, second_phone):
        assert client.get("/v1/me", headers=bearer(t)).status_code == 410  # the app then erases its copy
    assert client.get("/v1/me", headers=bearer(other_token)).status_code == 200


def test_processed_webhooks_stay_but_point_at_nobody(client, db, user):
    token = fill_everything(db, user)
    client.delete("/v1/me", headers=bearer(token))
    event = db.scalars(select(WebhookEvent).execution_options(populate_existing=True)).one()
    assert event.user_id is None and event.event_id == f"evt_{user.id}"


def test_needs_sign_in(client, user, db):
    assert client.delete("/v1/me").status_code == 401
    assert db.get(User, user.id) is not None


def test_same_number_can_start_again_from_nothing(client, db):
    first = sign_in(client)
    client.post("/v1/transactions", headers=bearer(first["token"]), json={
        "amount": "420.00", "merchant_name": "Zomato", "source": "MANUAL", "timestamp": NOW.isoformat()})
    client.put("/v1/budgets", json={"period": "DAILY", "limit_amount": "500"}, headers=bearer(first["token"]))
    client.get("/v1/budgets/status", headers=bearer(first["token"]))
    cached = lambda: [k for k in budgets.get_cache()._data if k.startswith(f"budget:{first['user_id']}:")]  # noqa: E731
    assert cached()
    client.delete("/v1/me", headers=bearer(first["token"]))
    assert not cached()

    db.query(auth.OtpChallenge).delete()  # skip the resend wait
    again = sign_in(client)
    assert again["is_new"] is True
    assert again["user_id"] != first["user_id"]  # ids are never reused
    assert client.get("/v1/transactions", headers=bearer(again["token"])).json() == []
    assert client.get("/v1/budgets/status", headers=bearer(again["token"])).json()["budgets"] == []


def test_deleting_does_not_reset_the_sms_limits(client):
    token = sign_in(client)["token"]
    client.delete("/v1/me", headers=bearer(token))
    assert client.post("/v1/auth/otp/request", json={"phone": "9123456789"}).status_code == 429


# ------------------------------------ the answer got lost, or other devices


def test_deleting_again_gives_the_same_answer(client, db, user):
    token = fill_everything(db, user)
    for _ in range(3):
        r = client.delete("/v1/me", headers=bearer(token))
        assert r.status_code == 200 and r.json() == {"ok": True}


def test_deleting_again_never_touches_a_new_account(client, db):
    old = sign_in(client)["token"]
    client.delete("/v1/me", headers=bearer(old))
    db.query(auth.OtpChallenge).delete()
    new = sign_in(client)["token"]
    assert client.delete("/v1/me", headers=bearer(old)).status_code == 200  # a very late resend
    assert client.get("/v1/me", headers=bearer(new)).status_code == 200


def test_only_devices_of_a_deleted_account_hear_that_it_is_gone(client, db, user):
    here, signed_out = auth.create_session(db, user), auth.create_session(db, user)
    auth.end_session(db, signed_out)
    client.delete("/v1/me", headers=bearer(here))
    assert client.post("/v1/transactions/batch", json=[], headers=bearer(here)).status_code == 410
    for token in (signed_out, "made-up"):
        assert client.get("/v1/me", headers=bearer(token)).status_code == 401
        assert client.delete("/v1/me", headers=bearer(token)).status_code == 401


def test_what_is_kept_about_devices(client, db, user):
    token = fill_everything(db, user)
    expired = auth.create_session(db, user, utcnow() - 2 * auth.SESSION_TTL)
    client.delete("/v1/me", headers=bearer(token))
    assert set(DeletedSession.__table__.columns.keys()) == {"token_hash", "expires_at"}  # nothing personal
    assert len(db.scalars(select(DeletedSession)).all()) == 1 and not auth.account_was_deleted(db, expired)
    assert auth.purge_deleted_sessions(db) == 0
    later = utcnow() + auth.SESSION_TTL
    assert not auth.account_was_deleted(db, token, later)  # even if the daily clean-up has not run
    assert auth.purge_deleted_sessions(db, later) == 1


def test_resend_while_the_first_is_still_deleting(sessions):
    # Only PostgreSQL shows a missing lock: SQLite lets one writer in at a time anyway.
    with sessions() as s:
        person = User(phone="+919123456789", trial_used_at=utcnow())
        s.add(person)
        s.commit()
        token = fill_everything(s, person)
    gate, errors = threading.Barrier(4), []

    def delete():
        with sessions() as s:
            me = auth.user_for_token(s, token)
            s.rollback()
            gate.wait(20)
            try:
                delete_account(s, me, FakeGateway)
            except Exception as exc:
                errors.append(exc)

    threads = [threading.Thread(target=delete) for _ in range(4)]
    [t.start() for t in threads]
    [t.join() for t in threads]
    assert errors == []
    with sessions() as s:
        assert s.scalars(select(User)).all() == [] and auth.account_was_deleted(s, token)


# ---------------------------------------------------------------- AutoPay


def subscribed(db, user, status="active"):
    user.autopay_mandate_id, user.subscription_status = "sub_1", status
    db.commit()
    return bearer(auth.create_session(db, user))


# "expired" can be our own doing (expire_lapsed) while Razorpay is still retrying.
@pytest.mark.parametrize("status", ["pending_mandate", "trial", "active", "past_due", "expired"])
def test_autopay_is_stopped_at_once(client, db, user, gateway, status):
    assert client.delete("/v1/me", headers=subscribed(db, user, status)).status_code == 200
    assert gateway.cancelled == [("sub_1", False)]


@pytest.mark.parametrize("ours, razorpay", [("cancelled", "active"), ("expired", "completed"),
                                            ("active", "cancelled")])
def test_ended_subscriptions_are_not_cancelled_twice(client, db, user, gateway, ours, razorpay):
    gateway.status = razorpay
    assert client.delete("/v1/me", headers=subscribed(db, user, ours)).status_code == 200
    assert gateway.cancelled == []


@pytest.mark.parametrize("broken", ["status", "cancel"])
def test_nothing_is_deleted_if_autopay_cannot_be_stopped(client, db, user, gateway, monkeypatch, broken):
    def fail(*a, **k):
        raise httpx.ConnectError("down") if broken == "status" else refused(502)
    monkeypatch.setattr(gateway, "subscription_status" if broken == "status" else "cancel_subscription", fail)
    headers = subscribed(db, user)
    r = client.delete("/v1/me", headers=headers)
    assert r.status_code == 503 and "nothing was deleted" in r.json()["detail"]
    assert client.get("/v1/me", headers=headers).status_code == 200


def test_not_deleted_if_payments_are_not_configured(client, db, user):
    headers = subscribed(db, user)
    assert client.delete("/v1/me", headers=headers).status_code == 503
    assert client.get("/v1/me", headers=headers).status_code == 200


def test_abandoned_checkout_does_not_block_deletion(client, db, user, gateway, monkeypatch):
    gateway.status = "created"
    monkeypatch.setattr(gateway, "cancel_subscription", lambda *a, **k: (_ for _ in ()).throw(refused()))
    assert client.delete("/v1/me", headers=subscribed(db, user, "pending_mandate")).status_code == 200


def test_late_webhook_does_not_attach_to_anyone(client, db, user, gateway, caplog):
    old_id = user.id
    client.delete("/v1/me", headers=subscribed(db, user, "pending_mandate"))
    newcomer = User(phone="+919000000000")
    db.add(newcomer)
    db.commit()
    body = json.dumps({"event": "subscription.authenticated", "payload": {"subscription": {"entity": {
        "id": "sub_1", "notes": {"user_id": str(old_id)}}}}}).encode()
    assert subs.handle_webhook(db, "evt_late", body, NOW) == "ignored: unknown subscription"
    assert newcomer.subscription_status == "none" and newcomer.autopay_mandate_id is None
    assert "cancel it in the Razorpay" in caplog.text


def test_new_checkout_ends_the_subscription_it_replaces(db, user, plans):  # noqa: F811
    gw = FakeGateway()
    subs.start_trial_checkout(db, user, gw, now=NOW)
    assert gw.cancelled == []
    gw.status = "created"  # opened, never approved
    subs.start_trial_checkout(db, user, gw, now=NOW + timedelta(minutes=5))
    assert gw.cancelled == [("sub_1", False)] and user.autopay_mandate_id == "sub_2"


def test_razorpay_status_request():
    def handler(request):
        assert request.method == "GET" and request.url.path == "/v1/subscriptions/sub_9"
        return httpx.Response(200, json={"id": "sub_9", "status": "halted"})
    http = httpx.Client(base_url="https://api.razorpay.com/v1", transport=httpx.MockTransport(handler))
    assert RazorpayGateway("k", "s", client=http).subscription_status("sub_9") == "halted"


# --------------------------------------------------------------- web page


def test_web_page_runs_only_its_own_script(client):
    r = client.get("/delete-account")
    assert r.status_code == 200 and "UPI Expense Tracker" in r.text
    csp = r.headers["content-security-policy"]
    for tag in ("script", "style"):
        content = re.search(rf"<{tag}>(.*?)</{tag}>", r.text, re.S)[1]
        digest = base64.b64encode(hashlib.sha256(content.encode()).digest()).decode()
        assert f"{tag}-src 'sha256-{digest}'" in csp
    assert "frame-ancestors 'none'" in csp
