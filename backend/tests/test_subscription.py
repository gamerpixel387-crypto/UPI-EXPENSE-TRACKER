import hashlib
import hmac
import json
from datetime import datetime, timedelta, timezone

import httpx
import pytest

from app.models import User
from app.payments import subscription as subs
from app.payments.razorpay import verify_webhook_signature
from tests.conftest import NOW


class FakeGateway:
    def __init__(self):
        self.created, self.cancelled = [], []
        self.status = "active"

    def create_subscription(self, **kw):
        self.created.append(kw)
        return {"id": f"sub_{len(self.created)}"}

    def cancel_subscription(self, subscription_id, at_cycle_end):
        self.cancelled.append((subscription_id, at_cycle_end))
        return {"id": subscription_id, "status": "cancelled"}

    def subscription_status(self, subscription_id):
        return self.status


@pytest.fixture(autouse=True)
def plans(monkeypatch):
    from app.config import get_settings
    s = get_settings()
    monkeypatch.setattr(s, "razorpay_monthly_plan_id", "plan_m")
    monkeypatch.setattr(s, "razorpay_yearly_plan_id", "plan_y")


def unix(dt: datetime) -> int:
    return int(dt.replace(tzinfo=timezone.utc).timestamp())


def event(name, sub_id="sub_1", payment_amount=None, **sub_fields):
    payload = {"subscription": {"entity": {"id": sub_id, **sub_fields}}}
    if payment_amount is not None:
        payload["payment"] = {"entity": {"amount": payment_amount}}
    return json.dumps({"event": name, "payload": payload}).encode()


def checkout(db, user, gw=None, plan="monthly"):
    return subs.start_trial_checkout(db, user, gw or FakeGateway(), plan, now=NOW)


def test_signature_verification():
    body = b'{"event":"x"}'
    sig = hmac.new(b"secret", body, hashlib.sha256).hexdigest()
    assert verify_webhook_signature(body, sig, "secret")
    assert not verify_webhook_signature(body, sig, "other")
    assert not verify_webhook_signature(body, None, "secret")
    assert not verify_webhook_signature(body, sig, "")


def test_checkout_creates_rs1_trial_starting_in_7_days(db, user):
    gw = FakeGateway()
    out = checkout(db, user, gw)
    call = gw.created[0]
    assert call["plan_id"] == "plan_m" and call["trial_amount_paise"] == 100
    assert call["start_at"] == unix(NOW + timedelta(days=7))
    assert call["notes"] == {"user_id": str(user.id), "plan": "monthly"}
    assert out["trial_amount_rupees"] == 1.0 and out["subscription_id"] == "sub_1"
    assert user.subscription_status == "pending_mandate"


def test_checkout_yearly_and_unconfigured_plan(db, user, monkeypatch):
    gw = FakeGateway()
    checkout(db, user, gw, plan="yearly")
    assert gw.created[0]["plan_id"] == "plan_y" and gw.created[0]["total_count"] == 10
    from app.config import get_settings
    monkeypatch.setattr(get_settings(), "razorpay_monthly_plan_id", None)
    with pytest.raises(subs.SubscriptionError, match="plan not configured"):
        checkout(db, user)


def test_full_lifecycle(db, user):
    checkout(db, user)
    trial_end = NOW + timedelta(days=7)

    assert subs.handle_webhook(db, "e1", event("subscription.authenticated",
                                               start_at=unix(trial_end)), NOW) == "pending_mandate -> trial"
    assert user.trial_end_date == trial_end and subs.has_premium(user, NOW)

    renews = trial_end + timedelta(days=30)
    out = subs.handle_webhook(db, "e2", event("subscription.charged", payment_amount=9900,
                                              current_end=unix(renews)), trial_end)
    assert out == "trial -> active" and user.current_period_end == renews

    assert subs.handle_webhook(db, "e3", event("subscription.pending"), renews) == "active -> past_due"
    assert subs.has_premium(user, renews + timedelta(days=2))  # grace period
    assert not subs.has_premium(user, renews + timedelta(days=4))

    assert subs.handle_webhook(db, "e4", event("subscription.halted"), renews) == "past_due -> expired"
    assert not subs.has_premium(user, renews)


def test_duplicate_webhook_is_processed_once(db, user):
    checkout(db, user)
    body = event("subscription.authenticated", start_at=unix(NOW + timedelta(days=7)))
    assert subs.handle_webhook(db, "dup", body, NOW) == "pending_mandate -> trial"
    assert subs.handle_webhook(db, "dup", body, NOW) == "duplicate"


def test_rs1_authorisation_reported_as_charged_does_not_activate(db, user):
    checkout(db, user)
    out = subs.handle_webhook(db, "e1", event("subscription.charged", payment_amount=100,
                                              start_at=unix(NOW + timedelta(days=7))), NOW)
    assert out == "pending_mandate -> trial" and user.subscription_status == "trial"
    out = subs.handle_webhook(db, "e2", event("subscription.charged", payment_amount=100), NOW)
    assert out.startswith("noop") and user.subscription_status == "trial"


def test_out_of_order_and_unknown_events_are_ignored(db, user):
    checkout(db, user)
    assert subs.handle_webhook(db, "e1", event("subscription.halted"), NOW).startswith("ignored")
    assert subs.handle_webhook(db, "e2", event("refund.created"), NOW).startswith("ignored: unhandled")
    assert subs.handle_webhook(db, "e3", event("subscription.charged", sub_id="sub_zzz"),
                               NOW) == "ignored: unknown subscription"
    assert user.subscription_status == "pending_mandate"


def test_user_found_via_notes_when_mandate_id_missing(db, user):
    user.subscription_status = "pending_mandate"
    db.commit()
    body = json.dumps({"event": "subscription.authenticated", "payload": {"subscription": {
        "entity": {"id": "sub_new", "notes": {"user_id": str(user.id)}}}}}).encode()
    assert subs.handle_webhook(db, "e1", body, NOW) == "pending_mandate -> trial"
    # trial_end falls back to now + trial_days when start_at is absent
    assert user.trial_end_date == NOW + timedelta(days=7)


def test_notes_pointing_at_user_with_other_subscription_is_ignored(db, user):
    checkout(db, user)  # user now owns sub_1
    body = json.dumps({"event": "subscription.authenticated", "payload": {"subscription": {
        "entity": {"id": "sub_other", "notes": {"user_id": str(user.id)}}}}}).encode()
    assert subs.handle_webhook(db, "e1", body, NOW) == "ignored: unknown subscription"


def test_cancel_during_trial_is_immediate_and_keeps_trial_access(db, user):
    gw = FakeGateway()
    checkout(db, user, gw)
    subs.handle_webhook(db, "e1", event("subscription.authenticated",
                                        start_at=unix(NOW + timedelta(days=7))), NOW)
    out = subs.cancel(db, user, gw, NOW)
    assert gw.cancelled == [("sub_1", False)]  # no Rs 99 charge ever happens
    assert out["status"] == "cancelled"
    assert subs.has_premium(user, NOW + timedelta(days=6))
    assert not subs.has_premium(user, NOW + timedelta(days=8))
    # Razorpay's own cancelled webhook afterwards is a no-op
    assert subs.handle_webhook(db, "e2", event("subscription.cancelled"), NOW).startswith("ignored")


def test_cancel_when_active_stops_at_cycle_end(db, user):
    gw = FakeGateway()
    checkout(db, user, gw)
    end = NOW + timedelta(days=37)
    subs.handle_webhook(db, "e1", event("subscription.charged", payment_amount=9900,
                                        current_end=unix(end)), NOW)
    subs.cancel(db, user, gw, NOW)
    assert gw.cancelled == [("sub_1", True)] and user.access_until == end


def test_cancel_pending_mandate_ends_access_now(db, user):
    checkout(db, user)
    out = subs.cancel(db, user, FakeGateway(), NOW)
    assert out["access_until"] == NOW.isoformat() + "Z"


def test_cancel_without_subscription_fails(db, user):
    with pytest.raises(subs.SubscriptionError):
        subs.cancel(db, user, FakeGateway(), NOW)


def test_cancelled_webhook_from_razorpay(db, user):
    checkout(db, user)
    end = NOW + timedelta(days=30)
    subs.handle_webhook(db, "e1", event("subscription.charged", payment_amount=9900,
                                        current_end=unix(end)), NOW)
    assert subs.handle_webhook(db, "e2", event("subscription.cancelled"), NOW) == "active -> cancelled"
    assert user.access_until == end
    assert subs.handle_webhook(db, "e3", event("subscription.completed"), NOW) == "cancelled -> expired"


def test_cannot_double_subscribe_but_can_resubscribe_without_new_trial(db, user):
    gw = FakeGateway()
    checkout(db, user, gw)
    subs.handle_webhook(db, "e1", event("subscription.authenticated",
                                        start_at=unix(NOW + timedelta(days=7))), NOW)
    with pytest.raises(subs.SubscriptionError, match="already"):
        checkout(db, user, gw)

    user.subscription_status = "expired"
    db.commit()
    out = checkout(db, user, gw)
    assert gw.created[-1]["trial_amount_paise"] == 0
    assert out["trial_amount_rupees"] == 0
    assert gw.created[-1]["start_at"] == unix(NOW + timedelta(minutes=5))
    assert user.trial_end_date is None


def start_trial(db, user, gw):
    checkout(db, user, gw)
    subs.handle_webhook(db, "e1", event("subscription.authenticated",
                                        start_at=unix(NOW + timedelta(days=7))), NOW)
    assert user.subscription_status == "trial"


@pytest.mark.parametrize("plan", ["monthly", "yearly"])
def test_cancelling_the_trial_does_not_earn_another(db, user, plan):
    gw = FakeGateway()
    start_trial(db, user, gw)
    subs.cancel(db, user, gw, now=NOW + timedelta(days=6))
    out = subs.start_trial_checkout(db, user, gw, plan, now=NOW + timedelta(days=8))
    assert out["trial_amount_rupees"] == 0 and gw.created[-1]["trial_amount_paise"] == 0
    assert gw.created[-1]["start_at"] == unix(NOW + timedelta(days=8, minutes=5))


def test_paying_without_the_trial_webhook_also_uses_it_up(db, user):
    gw = FakeGateway()
    checkout(db, user, gw)
    subs.handle_webhook(db, "e1", event("subscription.charged", payment_amount=9900), NOW)
    subs.handle_webhook(db, "e2", event("subscription.halted"), NOW)
    assert user.subscription_status == "expired"
    assert checkout(db, user, gw)["trial_amount_rupees"] == 0


def test_abandoned_checkouts_keep_the_trial(db, user):
    gw = FakeGateway()
    gw.status = "created"
    for _ in range(3):
        assert checkout(db, user, gw)["trial_amount_rupees"] == 1.0
    assert user.trial_used_at is None


def test_paid_days_left_after_cancelling_are_not_lost_or_charged_twice(db, user):
    gw = FakeGateway()
    start_trial(db, user, gw)
    subs.cancel(db, user, gw, now=NOW + timedelta(days=2))
    with pytest.raises(subs.SubscriptionError, match="already have Premium"):
        subs.start_trial_checkout(db, user, gw, now=NOW + timedelta(days=3))
    assert subs.has_premium(user, NOW + timedelta(days=6))


@pytest.mark.parametrize("razorpay", ["authenticated", "active"])
def test_second_tap_before_the_webhook_does_not_charge_again(db, user, razorpay):
    gw = FakeGateway()
    checkout(db, user, gw)
    gw.status = razorpay
    with pytest.raises(subs.SubscriptionError, match="payment went through"):
        checkout(db, user, gw)
    assert len(gw.created) == 1 and gw.cancelled == []
    assert subs.handle_webhook(db, "e1", event("subscription.authenticated",
                                               start_at=unix(NOW + timedelta(days=7))), NOW).endswith("trial")


def test_late_charge_after_expiry_reactivates(db, user):
    checkout(db, user)
    user.subscription_status = "expired"
    db.commit()
    assert subs.handle_webhook(db, "e1", event("subscription.charged", payment_amount=9900),
                               NOW) == "expired -> active"


def test_expire_lapsed(db, user):
    other = User(phone="9000000001", subscription_status="trial",
                 trial_end_date=NOW + timedelta(days=2))
    user.subscription_status = "cancelled"
    user.access_until = NOW - timedelta(seconds=1)
    db.add(other)
    db.commit()
    assert subs.expire_lapsed(db, NOW) == 1
    assert user.subscription_status == "expired" and other.subscription_status == "trial"


@pytest.mark.parametrize("status,fields,expected", [
    ("none", {}, False), ("expired", {}, False), ("active", {}, True),
    ("trial", {}, False), ("past_due", {}, False), ("cancelled", {}, False),
    ("trial", {"trial_end_date": NOW + timedelta(hours=1)}, True),
    ("trial", {"trial_end_date": NOW - timedelta(days=2)}, True),  # inside 3-day grace
    ("trial", {"trial_end_date": NOW - timedelta(days=4)}, False),
])
def test_has_premium(status, fields, expected):
    assert subs.has_premium(User(phone="1", subscription_status=status, **fields), NOW) is expected


# ---------------------------------------------------- cancelling goes wrong


def paying(db, user, gw):
    checkout(db, user, gw)
    subs.handle_webhook(db, "e1", event("subscription.charged", payment_amount=9900,
                                        current_end=unix(NOW + timedelta(days=30))), NOW)


def failing(monkeypatch, gw, exc):
    def fail(*a, **k):
        raise exc
    monkeypatch.setattr(gw, "cancel_subscription", fail)


REFUSED = httpx.HTTPStatusError("no", request=httpx.Request("POST", "https://x"), response=httpx.Response(400))


@pytest.mark.parametrize("start", [start_trial, paying])
def test_second_tap_on_cancel_gives_the_same_answer(db, user, start):
    gw = FakeGateway()
    start(db, user, gw)
    first = subs.cancel(db, user, gw, NOW)
    assert subs.cancel(db, user, gw, NOW + timedelta(minutes=1)) == first
    assert len(gw.cancelled) == 1


@pytest.mark.parametrize("start", [start_trial, paying])
@pytest.mark.parametrize("exc", [httpx.ConnectError("down"), httpx.ReadTimeout("slow"), REFUSED])
def test_not_cancelled_unless_razorpay_agrees(db, user, monkeypatch, start, exc):
    gw = FakeGateway()
    start(db, user, gw)
    before = user.subscription_status
    failing(monkeypatch, gw, exc)
    with pytest.raises(subs.PaymentsUnavailable):
        subs.cancel(db, user, gw, NOW)
    assert user.subscription_status == before and user.access_until is None


@pytest.mark.parametrize("start", [start_trial, paying])
def test_already_cancelled_at_razorpay_counts_as_cancelled(db, user, monkeypatch, start):
    """It worked the first time, but Razorpay's answer to us got lost."""
    gw = FakeGateway()
    start(db, user, gw)
    gw.status = "cancelled"
    failing(monkeypatch, gw, REFUSED)
    assert subs.cancel(db, user, gw, NOW)["status"] == "cancelled"
    assert subs.has_premium(user, NOW + timedelta(days=5))
