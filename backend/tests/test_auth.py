import threading
from datetime import timedelta

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import create_engine, func, select
from sqlalchemy.orm import sessionmaker

from app import auth
from app.auth import AuthError
from app.config import Settings, get_settings
from app.db import Base, get_db
from app.main import app
from app.models import OtpChallenge, User, UserSession
from app.timeutil import utcnow
from tests.conftest import NOW

PHONE = "+919123456789"


class FakeSender:
    def __init__(self, fail=False):
        self.sent, self.fail = [], fail

    def send(self, phone, code):
        if self.fail:
            raise RuntimeError("provider down")
        self.sent.append((phone, code))


def ask(db, at=NOW, phone=PHONE, ip="1.1.1.1"):
    return auth.request_code(db, phone, ip, FakeSender(), at)


def wrong(code):
    return f"{(int(code) + 1) % 1_000_000:06d}"


@pytest.fixture()
def client(db):
    app.dependency_overrides[get_db] = lambda: db
    yield TestClient(app, client=("127.0.0.1", 50000))
    app.dependency_overrides.clear()


def sign_in(client, phone="9123456789"):
    code = client.post("/v1/auth/otp/request", json={"phone": phone}).json()["test_code"]
    return client.post("/v1/auth/otp/verify", json={"phone": phone, "code": code}).json()


def bearer(token):
    return {"Authorization": f"Bearer {token}"}


# ------------------------------------------------------------------ codes


@pytest.mark.parametrize("raw", ["9123456789", "+919123456789", "919123456789", "09123456789",
                                 "+91 91234 56789", "91234-56789"])
def test_every_way_of_writing_a_number_is_one_account(raw):
    assert auth.normalise_phone(raw) == PHONE


@pytest.mark.parametrize("raw", ["", "12345", "5123456789", "+14155550123", "91234567890", "abcdefghij"])
def test_other_numbers_are_refused(raw):
    with pytest.raises(AuthError) as e:
        auth.normalise_phone(raw)
    assert e.value.status == 422


def test_code_is_sent_once_and_stored_only_as_a_hash(db):
    sender = FakeSender()
    code = auth.request_code(db, PHONE, "1.1.1.1", sender, NOW)
    assert sender.sent == [(PHONE, code)] and len(code) == 6 and code.isdigit()
    ch = db.scalars(select(OtpChallenge)).one()
    assert code not in (ch.code_hash, ch.salt)


def test_code_works_once(db):
    code = ask(db)
    auth.verify_code(db, PHONE, code, NOW)
    with pytest.raises(AuthError):
        auth.verify_code(db, PHONE, code, NOW)


def test_code_expires(db):
    code = ask(db)
    with pytest.raises(AuthError):
        auth.verify_code(db, PHONE, code, NOW + auth.CODE_TTL)


def test_code_is_for_one_phone(db):
    code = ask(db)
    with pytest.raises(AuthError):
        auth.verify_code(db, "+919000000000", code, NOW)


def test_new_code_replaces_the_old_one(db):
    old = ask(db)
    later = NOW + auth.RESEND_AFTER
    new = ask(db, later)
    if old != new:
        with pytest.raises(AuthError):
            auth.verify_code(db, PHONE, old, later)
    auth.verify_code(db, PHONE, new, later)


def test_five_wrong_guesses_kill_the_code(db):
    code = ask(db)
    for _ in range(auth.MAX_ATTEMPTS):
        with pytest.raises(AuthError):
            auth.verify_code(db, PHONE, wrong(code), NOW)
    with pytest.raises(AuthError, match="Too many"):
        auth.verify_code(db, PHONE, code, NOW)


def test_phone_limits(db):
    ask(db)
    with pytest.raises(AuthError) as e:
        ask(db, NOW + timedelta(seconds=10))
    assert e.value.status == 429 and 20 <= e.value.retry_after <= 21

    for i in range(1, auth.MAX_PER_PHONE_HOUR):
        ask(db, NOW + timedelta(minutes=i))
    with pytest.raises(AuthError, match="hour"):
        ask(db, NOW + timedelta(minutes=30))
    ask(db, NOW + timedelta(minutes=30), phone="+919000000000")  # others are not affected

    for i in range(auth.MAX_PER_PHONE_DAY - auth.MAX_PER_PHONE_HOUR):
        ask(db, NOW + timedelta(hours=2 + i))
    with pytest.raises(AuthError, match="tomorrow"):
        ask(db, NOW + timedelta(hours=20))


def test_ip_limit_covers_many_phones(db, monkeypatch):
    monkeypatch.setattr(auth, "MAX_PER_IP_HOUR", 3)
    for i in range(3):
        ask(db, phone=f"+91900000000{i}", ip=f"2001:db8::{i}")  # one /64, so one caller
    with pytest.raises(AuthError) as e:
        ask(db, phone="+919000000009", ip="2001:db8::9")
    assert e.value.status == 429
    ask(db, phone="+919000000009", ip="2001:db8:0:1::1")


def test_failed_sms_can_be_retried_at_once(db):
    with pytest.raises(AuthError) as e:
        auth.request_code(db, PHONE, "1.1.1.1", FakeSender(fail=True), NOW)
    assert e.value.status == 503
    ask(db)


def test_old_codes_are_deleted(db):
    ask(db)
    ask(db, NOW + timedelta(days=1, seconds=1))
    assert db.scalar(select(func.count(OtpChallenge.id))) == 1


def test_daily_clean_up_erases_old_codes_only(db):
    ask(db)
    assert auth.purge_codes(db, NOW + timedelta(hours=23)) == 0
    assert auth.purge_codes(db, NOW + timedelta(hours=25)) == 1


def _in_parallel(tmp_path, n, work):
    """Run ``work(session)`` in n threads at once, each with its own connection."""
    engine = create_engine(f"sqlite:///{tmp_path / 'race.db'}", connect_args={"timeout": 30})
    Base.metadata.create_all(engine)
    make = sessionmaker(bind=engine, autoflush=False, expire_on_commit=False)
    with make() as s:
        code = auth.request_code(s, PHONE, "1.1.1.1", FakeSender(), NOW)
    gate, results = threading.Barrier(n), []

    def run():
        with make() as s:
            gate.wait()
            try:
                results.append(work(s, code) or "ok")
            except AuthError as exc:
                results.append(exc.message)

    threads = [threading.Thread(target=run) for _ in range(n)]
    [t.start() for t in threads]
    [t.join() for t in threads]
    engine.dispose()
    assert len(results) == n
    return results


def test_parallel_guesses_share_the_limit(tmp_path):
    results = _in_parallel(tmp_path, 12, lambda s, code: auth.verify_code(s, PHONE, wrong(code), NOW))
    assert results.count("That code is wrong or has expired.") == auth.MAX_ATTEMPTS
    assert sum("Too many" in r for r in results) == 12 - auth.MAX_ATTEMPTS


def test_parallel_sign_ins_with_one_code(tmp_path):
    results = _in_parallel(tmp_path, 4, lambda s, code: auth.verify_code(s, PHONE, code, NOW))
    assert results.count("ok") == 1


def test_parallel_requests_send_at_most_one_code(tmp_path):
    later = NOW + timedelta(minutes=1)
    results = _in_parallel(tmp_path, 8, lambda s, _: ask(s, later) and "ok")
    assert results.count("ok") <= 1


# --------------------------------------------------------------- sessions


def test_session_lasts_while_used_and_ends_when_not(db, user):
    token = auth.create_session(db, user, NOW)
    assert auth.user_for_token(db, token, NOW).id == user.id
    almost = NOW + auth.SESSION_TTL - timedelta(days=1)
    assert auth.user_for_token(db, token, almost).id == user.id  # used: the 90 days restart
    assert auth.user_for_token(db, token, almost + auth.SESSION_TTL - timedelta(seconds=1))
    assert auth.user_for_token(db, token, NOW + 4 * auth.SESSION_TTL) is None


def test_token_is_stored_only_as_a_hash(db, user):
    token = auth.create_session(db, user, NOW)
    stored = db.scalars(select(UserSession)).one().token_hash
    assert stored != token
    assert auth.user_for_token(db, stored, NOW) is None


# -------------------------------------------------------------------- API


def test_sign_in_creates_then_reuses_the_account(client, db):
    first = sign_in(client)
    assert first["is_new"] is True
    assert client.get("/v1/me", headers=bearer(first["token"])).json()["id"] == first["user_id"]

    db.execute(OtpChallenge.__table__.delete())  # skip the resend wait
    again = sign_in(client, "+91 91234 56789")
    assert again["is_new"] is False and again["user_id"] == first["user_id"]
    assert again["token"] != first["token"]
    assert db.scalar(select(func.count(User.id))) == 1


def test_asking_for_a_code_does_not_reveal_accounts(client, user):
    known = client.post("/v1/auth/otp/request", json={"phone": user.phone})
    unknown = client.post("/v1/auth/otp/request", json={"phone": "9000000000"})
    assert known.status_code == unknown.status_code == 200
    assert known.json().keys() == unknown.json().keys()


def test_bad_credentials_get_401(client, user):
    sign_in(client)
    for headers in ({}, {"X-User-Id": str(user.id)}, bearer(str(user.id)), bearer("x" * 43),
                    {"Authorization": "Basic abc"}):
        assert client.get("/v1/me", headers=headers).status_code == 401
    assert client.post("/v1/users", json={"phone": "9000000000"}).status_code == 404


def test_every_route_needs_sign_in_except_the_open_ones():
    open_routes = {"/health", "/v1/auth/otp/request", "/v1/auth/otp/verify", "/v1/webhooks/razorpay"}
    paths = app.openapi()["paths"]
    unprotected = {p for p, ops in paths.items() if any("security" not in op for op in ops.values())}
    assert unprotected == open_routes


def test_users_see_only_their_own_data(client):
    a, b = (sign_in(client, p)["token"] for p in ("9123456789", "9000000000"))
    client.post("/v1/transactions", headers=bearer(a), json={
        "amount": "420.00", "merchant_name": "Zomato", "source": "MANUAL",
        "timestamp": (utcnow() - timedelta(minutes=5)).isoformat()})
    assert len(client.get("/v1/transactions", headers=bearer(a)).json()) == 1
    assert client.get("/v1/transactions", headers=bearer(b)).json() == []


def test_logout_ends_one_session_and_logout_all_ends_every_one(client, db, user):
    t1, t2, t3 = (auth.create_session(db, user) for _ in range(3))
    assert client.post("/v1/auth/logout", headers=bearer(t1)).status_code == 200
    assert client.get("/v1/me", headers=bearer(t1)).status_code == 401
    assert client.get("/v1/me", headers=bearer(t2)).status_code == 200
    assert client.post("/v1/auth/logout-all", headers=bearer(t2)).status_code == 200
    assert client.get("/v1/me", headers=bearer(t3)).status_code == 401


def test_nobody_can_sign_in_until_a_sender_is_set(client, monkeypatch):
    assert Settings.model_fields["otp_provider"].default == "none"
    monkeypatch.setattr(get_settings(), "otp_provider", "none")
    r = client.post("/v1/auth/otp/request", json={"phone": "9123456789"})
    assert r.status_code == 503 and "test_code" not in r.text


def test_test_codes_stay_on_this_computer(client, db):
    body = {"phone": "9123456789"}
    remote = TestClient(app, client=("203.0.113.5", 50000))
    r = remote.post("/v1/auth/otp/request", json=body)
    assert r.status_code == 200 and "test_code" not in r.json()

    db.execute(OtpChallenge.__table__.delete())
    r = client.post("/v1/auth/otp/request", json=body, headers={"X-Forwarded-For": "127.0.0.1"})
    assert r.status_code == 200 and "test_code" not in r.json()


def test_errors_are_readable(client):
    r = client.post("/v1/auth/otp/request", json={"phone": "123"})
    assert r.status_code == 422 and r.json()["detail"] == "Enter a valid 10-digit Indian mobile number."
    client.post("/v1/auth/otp/request", json={"phone": "9123456789"})
    r = client.post("/v1/auth/otp/request", json={"phone": "9123456789"})
    assert r.status_code == 429 and 1 <= int(r.headers["retry-after"]) <= 31
