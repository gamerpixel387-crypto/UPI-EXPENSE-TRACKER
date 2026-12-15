"""Outbound HTTP clients, exercised against httpx.MockTransport (no network).

These pin the request shapes we send to Anthropic, Sarvam and Razorpay, so an
SDK upgrade or a refactor that changes them fails here rather than in prod.
"""

import json

import anthropic
import httpx
import httpx2  # the anthropic SDK 2.x transport
import pytest

from app.ai import assistant, tools
from app.ai.speech import SarvamSpeech, get_speech_provider
from app.config import get_settings
from app.payments.razorpay import API_BASE, RazorpayGateway
from tests.conftest import NOW


def recorder(response_json, status=200):
    calls = []

    def handler(request: httpx.Request) -> httpx.Response:
        calls.append(request)
        return httpx.Response(status, json=response_json)

    return calls, handler


# ------------------------------------------------------------- Anthropic


def test_real_sdk_builds_the_expected_request(db, user):
    calls = []

    def handler(request):
        calls.append(request)
        return httpx2.Response(200, json=RESPONSE)

    RESPONSE = {
        "id": "msg_1", "type": "message", "role": "assistant", "model": "claude-opus-5-5",
        "content": [{"type": "text", "text": "Nothing to calculate there."}],
        "stop_reason": "end_turn", "stop_sequence": None,
        "usage": {"input_tokens": 10, "output_tokens": 5},
    }
    client = anthropic.Anthropic(api_key="test-key", max_retries=0,
                                 http_client=httpx2.Client(transport=httpx2.MockTransport(handler)))

    reply = assistant.ask(db, user.id, "hello", "en-IN", client, NOW)

    assert reply.text == "Nothing to calculate there." and reply.grounded
    req = calls[0]
    assert req.url.path == "/v1/messages"
    assert "server-side-fallback-2026-07-01" in req.headers["anthropic-beta"]
    body = json.loads(req.content)
    assert body["model"] == get_settings().anthropic_model
    assert body["fallbacks"] == "default"
    assert body["output_config"] == {"effort": get_settings().anthropic_effort}
    assert body["cache_control"] == {"type": "ephemeral"}
    assert "thinking" not in body  # Opus 5.5: adaptive by default; disabling it is a 400
    assert "tool_choice" not in body  # forced tool choice is a 400 on Opus 5.5
    assert [t["name"] for t in body["tools"]] == [t["name"] for t in tools.TOOLS]
    assert all(t["strict"] is True for t in body["tools"])


# --------------------------------------------------------------- Sarvam


def test_sarvam_transcribe_and_synthesize():
    calls = []

    def handler(request: httpx.Request) -> httpx.Response:
        calls.append(request)
        if request.url.path == "/speech-to-text":
            return httpx.Response(200, json={"transcript": " kitna kharcha hua ", "language_code": "hi-IN"})
        return httpx.Response(200, json={"audios": ["UklGRg=="]})

    s = SarvamSpeech("key", "https://api.sarvam.ai/", "saarika:v2.5", "bulbul:v2",
                     client=httpx.Client(transport=httpx.MockTransport(handler)))

    t = s.transcribe(b"RIFF", "q.wav", "xx-XX")  # unsupported hint -> auto-detect
    assert (t.text, t.language) == ("kitna kharcha hua", "hi-IN")
    stt = calls[0]
    assert stt.headers["api-subscription-key"] == "key"
    assert b'name="language_code"' in stt.content and b"unknown" in stt.content
    assert b'name="model"' in stt.content and b"saarika:v2.5" in stt.content

    assert s.synthesize("Namaste", "fr-FR") == "UklGRg=="
    tts = json.loads(calls[1].content)
    assert tts == {"text": "Namaste", "target_language_code": "en-IN", "model": "bulbul:v2"}


def test_sarvam_fallbacks_and_errors():
    def handler(request):
        if request.url.path == "/speech-to-text":
            return httpx.Response(200, json={})
        return httpx.Response(500, json={})

    s = SarvamSpeech("k", "https://x", "m", "m", client=httpx.Client(transport=httpx.MockTransport(handler)))
    assert s.transcribe(b"", "a.wav", "ta-IN").language == "ta-IN"
    with pytest.raises(httpx.HTTPStatusError):
        s.synthesize("hi", "en-IN")


def test_speech_provider_needs_key(monkeypatch):
    monkeypatch.setattr(get_settings(), "sarvam_api_key", None)
    assert get_speech_provider() is None
    monkeypatch.setattr(get_settings(), "sarvam_api_key", "k")
    assert isinstance(get_speech_provider(), SarvamSpeech)


# ------------------------------------------------------------- Razorpay


def gateway(handler):
    client = httpx.Client(base_url=API_BASE, auth=("rzp_test", "secret"),
                          transport=httpx.MockTransport(handler))
    return RazorpayGateway("rzp_test", "secret", client=client)


def test_razorpay_create_subscription_with_trial_addon():
    calls, handler = recorder({"id": "sub_123"})
    out = gateway(handler).create_subscription(plan_id="plan_m", start_at=1_800_000_000, total_count=120,
                                               trial_amount_paise=100, notes={"user_id": "1"})
    assert out == {"id": "sub_123"}
    req = calls[0]
    assert str(req.url) == f"{API_BASE}/subscriptions"
    assert req.headers["authorization"].startswith("Basic ")
    body = json.loads(req.content)
    assert body["plan_id"] == "plan_m" and body["start_at"] == 1_800_000_000
    assert body["addons"] == [{"item": {"name": "7-day trial", "amount": 100, "currency": "INR"}}]


def test_razorpay_no_addon_without_trial_and_cancel():
    calls, handler = recorder({"id": "sub_9"})
    gw = gateway(handler)
    gw.create_subscription(plan_id="p", start_at=1, total_count=1, trial_amount_paise=0, notes={})
    assert "addons" not in json.loads(calls[0].content)
    gw.cancel_subscription("sub_9", at_cycle_end=True)
    assert calls[1].url.path == "/v1/subscriptions/sub_9/cancel"
    assert json.loads(calls[1].content) == {"cancel_at_cycle_end": 1}


def test_razorpay_errors_raise():
    _, handler = recorder({"error": {"description": "bad"}}, status=400)
    with pytest.raises(httpx.HTTPStatusError):
        gateway(handler).cancel_subscription("sub_x", at_cycle_end=False)
