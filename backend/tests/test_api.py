import hashlib
import hmac
import json
from datetime import timedelta

import httpx
import pytest
from fastapi.testclient import TestClient

from app import api
from app.ai.assistant import AssistantReply
from app.ai.speech import Transcript
from app.config import get_settings
from app.db import get_db
from app.main import app
from app.timeutil import utcnow


@pytest.fixture()
def client(db, monkeypatch):
    app.dependency_overrides[get_db] = lambda: db
    monkeypatch.setattr(get_settings(), "razorpay_webhook_secret", "whsec")
    yield TestClient(app, client=("127.0.0.1", 50000))
    app.dependency_overrides.clear()


@pytest.fixture()
def uid(client):
    code = client.post("/v1/auth/otp/request", json={"phone": "9123456789"}).json()["test_code"]
    r = client.post("/v1/auth/otp/verify", json={"phone": "9123456789", "code": code}).json()
    _tokens[r["user_id"]] = r["token"]
    client.patch("/v1/me", json={"monthly_income": 60000}, headers=h(r["user_id"]))
    return r["user_id"]


_tokens: dict[int, str] = {}


def h(uid):
    return {"Authorization": f"Bearer {_tokens[uid]}"}


def test_health_and_auth(client, uid):
    assert client.get("/health").json() == {"status": "ok"}
    assert client.get("/v1/me").status_code == 401
    me = client.get("/v1/me", headers=h(uid)).json()
    assert me["subscription"]["status"] == "none" and me["monthly_income"] == 60000


def test_update_me_changes_only_what_is_sent(client, uid):
    r = client.patch("/v1/me", json={"preferred_language": "ta-IN"}, headers=h(uid)).json()
    assert r["preferred_language"] == "ta-IN" and r["monthly_income"] == 60000
    r = client.patch("/v1/me", json={"monthly_income": None}, headers=h(uid)).json()
    assert r["monthly_income"] is None and r["preferred_language"] == "ta-IN"
    assert client.patch("/v1/me", json={"monthly_income": -1}, headers=h(uid)).status_code == 422


def test_ingest_dedup_and_budget_flow(client, uid):
    now = utcnow()
    client.put("/v1/budgets", json={"period": "DAILY", "limit_amount": "500"}, headers=h(uid))
    body = {"amount": "420.00", "merchant_name": "Zomato", "source": "NOTIFICATION",
            "timestamp": (now - timedelta(minutes=5)).isoformat()}
    r = client.post("/v1/transactions", json=body, headers=h(uid)).json()
    assert r["status"] == "created" and r["transaction"]["category"] == "Food & Dining"

    aa = {**body, "source": "AA", "upi_ref": "412345678901"}
    assert client.post("/v1/transactions/batch", json=[aa], headers=h(uid)).json()["merged"] == 1
    assert len(client.get("/v1/transactions", headers=h(uid)).json()) == 1

    status = client.get("/v1/budgets/status", headers=h(uid)).json()
    assert status["budgets"][0]["spent"] == 420.0
    # Free tier: the live nudge is locked behind the paywall.
    assert status["nudge"]["should_nudge"] is False and status["nudge"]["locked"] is True


def test_validation_errors(client, uid):
    bad = {"amount": "-1", "source": "NOTIFICATION", "timestamp": utcnow().isoformat()}
    assert client.post("/v1/transactions", json=bad, headers=h(uid)).status_code == 422
    assert client.get("/v1/insights/summary?timeframe=forever", headers=h(uid)).status_code == 422
    assert client.get("/v1/simulate/sip?monthly_investment=0&annual_return_pct=12&years=1",
                      headers=h(uid)).status_code == 422
    big = [bad] * 1001
    assert client.post("/v1/transactions/batch", json=big, headers=h(uid)).status_code in (413, 422)


def test_aa_fi_data_endpoint(client, uid):
    acc = [{"maskedAccNumber": "XX5678", "Transactions": {"Transaction": [
        {"type": "DEBIT", "mode": "UPI", "amount": "99", "transactionTimestamp": utcnow().isoformat(),
         "narration": "UPI/DR/412345678999/BLINKIT/YESB/blinkit@yesbank/x"}]}}]
    assert client.post("/v1/aa/fi-data", json=acc, headers=h(uid)).json()["created"] == 1


def test_premium_gates_and_free_endpoints(client, uid):
    assert client.get("/v1/insights/leak-audit", headers=h(uid)).status_code == 200
    assert client.get("/v1/insights/summary", headers=h(uid)).status_code == 200
    assert client.get("/v1/insights/habits", headers=h(uid)).status_code == 402
    assert client.get("/v1/simulate/emi-prepayment?principal=100000&annual_rate=10&"
                      "tenure_months=12&extra_monthly_payment=0", headers=h(uid)).status_code == 402
    assert client.get("/v1/simulate/sip?monthly_investment=1000&annual_return_pct=12&years=1",
                      headers=h(uid)).json()["months"] == 12
    assert client.get("/v1/simulate/budget?monthly_income=1000", headers=h(uid)).json()["wants"] == 300.0
    assert client.post("/v1/loans", json={"loan_type": "HOME", "name": "Home", "principal_remaining": "100",
                                          "interest_rate_pa": "9", "emi_amount": "10",
                                          "due_day_of_month": 5}, headers=h(uid)).status_code == 201
    assert client.get("/v1/dues", headers=h(uid)).json()["loan_count"] == 1


def _make_premium(db, uid):
    from app.models import User
    user = db.get(User, uid)
    user.subscription_status = "active"
    db.commit()


def test_premium_user_gets_simulators(client, uid, db):
    _make_premium(db, uid)
    r = client.get("/v1/simulate/emi-prepayment?principal=100000&annual_rate=10&tenure_months=12"
                   "&extra_monthly_payment=1000", headers=h(uid))
    assert r.status_code == 200 and r.json()["months_saved"] >= 1
    assert client.get("/v1/insights/habits", headers=h(uid)).status_code == 200


def test_assistant_quota_and_errors(client, uid, db, monkeypatch):
    monkeypatch.setattr(api.assistant, "ask", lambda *a, **k: AssistantReply("ok"))
    for _ in range(api.FREE_ASSISTANT_QUERIES_PER_DAY):
        assert client.post("/v1/assistant/query", json={"text": "hi"}, headers=h(uid)).status_code == 200
    assert client.post("/v1/assistant/query", json={"text": "hi"}, headers=h(uid)).status_code == 402
    _make_premium(db, uid)
    assert client.post("/v1/assistant/query", json={"text": "hi"}, headers=h(uid)).json()["text"] == "ok"

    import anthropic
    import httpx

    req = httpx.Request("POST", "https://api.anthropic.com/v1/messages")
    errors = [
        (anthropic.RateLimitError("slow", response=httpx.Response(429, request=req), body=None), 503),
        (anthropic.APIConnectionError(request=req), 503),
        (anthropic.AuthenticationError("bad key", response=httpx.Response(401, request=req), body=None), 503),
        (api.assistant.AssistantNotConfigured(), 503),
        (api.OllamaUnavailable(), 503),
        (anthropic.InternalServerError("boom", response=httpx.Response(500, request=req), body=None), 502),
    ]
    for exc, code in errors:
        def boom(*a, _e=exc, **k):
            raise _e
        monkeypatch.setattr(api.assistant, "ask", boom)
        assert client.post("/v1/assistant/query", json={"text": "hi"}, headers=h(uid)).status_code == code


def test_claude_key_from_settings_is_used_and_missing_key_is_reported(monkeypatch):
    import anthropic

    from app.ai import assistant

    class Creds:
        auth_token = credentials = None

        def __init__(self, api_key=None):
            self.api_key = api_key

    monkeypatch.setattr(anthropic, "Anthropic", Creds)
    monkeypatch.setattr(assistant, "_client", None)
    monkeypatch.setattr(get_settings(), "anthropic_api_key", "")  # a blank line in .env
    with pytest.raises(assistant.AssistantNotConfigured):
        assistant.get_client()
    monkeypatch.setattr(get_settings(), "anthropic_api_key", "test-key")
    assert assistant.get_client().api_key == "test-key"


class FakeSpeech:
    def __init__(self, text="kitna kharcha hua"):
        self.text = text

    def transcribe(self, audio, filename, language_hint):
        return Transcript(self.text, "hi-IN")

    def synthesize(self, text, language):
        return "UklGRg=="


def test_voice_endpoint(client, uid, monkeypatch):
    files = {"audio": ("a.wav", b"RIFF....", "audio/wav")}
    monkeypatch.setattr(api, "get_speech_provider", lambda: None)
    assert client.post("/v1/assistant/voice", files=files, headers=h(uid)).status_code == 503

    monkeypatch.setattr(api, "get_speech_provider", lambda: FakeSpeech())
    monkeypatch.setattr(api.assistant, "ask", lambda db, u, text, lang: AssistantReply(f"[{lang}] {text}"))
    r = client.post("/v1/assistant/voice", files=files, headers=h(uid)).json()
    assert r["transcript"] == "kitna kharcha hua" and r["language"] == "hi-IN"
    assert r["text"] == "[hi-IN] kitna kharcha hua" and r["audio_base64"] == "UklGRg=="

    monkeypatch.setattr(api, "get_speech_provider", lambda: FakeSpeech(""))
    assert client.post("/v1/assistant/voice", files=files, headers=h(uid)).status_code == 422
    big = {"audio": ("a.wav", b"0" * (5 * 1024 * 1024 + 1), "audio/wav")}
    assert client.post("/v1/assistant/voice", files=big, headers=h(uid)).status_code == 413


def _sign(body: bytes) -> str:
    return hmac.new(b"whsec", body, hashlib.sha256).hexdigest()


def test_subscription_endpoints(client, uid, monkeypatch):
    assert client.post("/v1/subscription/checkout", headers=h(uid)).status_code == 503  # no keys

    class GW:
        def create_subscription(self, **kw):
            return {"id": "sub_api"}

        def cancel_subscription(self, sid, at_cycle_end):
            return {}

        def subscription_status(self, sid):
            if self.down:
                raise httpx.ConnectError("down")
            return "active"

        down = False

    gw = GW()
    monkeypatch.setattr(api, "_gateway", lambda: gw)
    monkeypatch.setattr(get_settings(), "razorpay_monthly_plan_id", "plan_m")
    assert client.post("/v1/subscription/checkout?plan=weekly", headers=h(uid)).status_code == 422
    assert client.get("/v1/subscription", headers=h(uid)).json()["trial_available"] is True
    out = client.post("/v1/subscription/checkout", headers=h(uid)).json()
    assert out["subscription_id"] == "sub_api" and out["trial_amount_rupees"] == 1.0

    body = json.dumps({"event": "subscription.authenticated",
                       "payload": {"subscription": {"entity": {"id": "sub_api"}}}}).encode()
    hdr = {"X-Razorpay-Signature": _sign(body), "X-Razorpay-Event-Id": "evt_1"}
    assert client.post("/v1/webhooks/razorpay", content=body, headers={**hdr,
                       "X-Razorpay-Signature": "bad"}).status_code == 400
    assert client.post("/v1/webhooks/razorpay", content=body,
                       headers={"X-Razorpay-Signature": _sign(body)}).status_code == 400
    r = client.post("/v1/webhooks/razorpay", content=body, headers=hdr).json()
    assert r["outcome"] == "pending_mandate -> trial"

    sub = client.get("/v1/subscription", headers=h(uid)).json()
    assert sub["status"] == "trial" and sub["premium"] and sub["renews_at"]
    assert sub["trial_available"] is False
    assert client.post("/v1/subscription/checkout", headers=h(uid)).status_code == 409

    gw.down = True
    r = client.post("/v1/subscription/cancel", headers=h(uid))
    assert r.status_code == 503 and "stop AutoPay in your UPI app" in r.json()["detail"]
    assert client.get("/v1/subscription", headers=h(uid)).json()["status"] == "trial"
    gw.down = False
    for _ in range(2):  # the second one: the answer to the first got lost
        assert client.post("/v1/subscription/cancel", headers=h(uid)).json()["status"] == "cancelled"


def test_gateway_requires_keys(monkeypatch):
    from fastapi import HTTPException
    monkeypatch.setattr(get_settings(), "razorpay_key_id", "rzp_test")
    monkeypatch.setattr(get_settings(), "razorpay_key_secret", "s")
    assert api._gateway() is not None
    monkeypatch.setattr(get_settings(), "razorpay_key_secret", None)
    with pytest.raises(HTTPException):
        api._gateway()
