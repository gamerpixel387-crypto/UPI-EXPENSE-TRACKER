"""The local-model provider, against a mock Ollama (no network, no model)."""

import json
from datetime import timedelta
from decimal import Decimal

import httpx
import pytest

from app.ai import assistant, tools
from app.ai.ollama import OllamaClient, OllamaUnavailable
from app.config import get_settings
from app.models import Transaction
from tests.conftest import NOW


def client_for(replies, calls):
    queue = iter(replies)

    def handler(request):
        calls.append(json.loads(request.content))
        return next(queue)

    return OllamaClient("http://ollama", "m", httpx.Client(
        base_url="http://ollama", transport=httpx.MockTransport(handler)))


def says(text, **kw):
    return httpx.Response(200, json={"message": {"role": "assistant", "content": text}, **kw})


def call(name, args):
    return httpx.Response(200, json={"message": {"role": "assistant", "content": "", "tool_calls": [
        {"function": {"name": name, "arguments": args}}]}})


def test_tool_loop_runs_on_a_local_model(db, user):
    db.add(Transaction(user_id=user.id, amount=Decimal("450"), type="DEBIT", merchant_name="Swiggy",
                       category="Food & Dining", source="NOTIFICATION", timestamp=NOW - timedelta(hours=2)))
    db.commit()
    calls = []
    client = client_for([
        call("get_spending_summary", {"timeframe": "today", "category": None, "merchants": "None"}),
        says("You spent ₹450 today."),
    ], calls)
    r = assistant.ask(db, user.id, "how much today?", "en-IN", client, NOW)
    assert r.text == "You spent ₹450 today." and r.grounded and not r.used_template
    assert r.cards[0]["data"]["total_spent"] == 450.0
    roles = [m["role"] for m in calls[1]["messages"]]
    assert roles == ["system", "user", "assistant", "tool"]
    assert calls[1]["messages"][3]["tool_name"] == "get_spending_summary"
    assert calls[0]["think"] is False and len(calls[0]["tools"]) == len(tools.TOOLS)


def test_invented_numbers_from_a_local_model_never_reach_the_user(db, user):
    client = client_for([
        call("simulate_sip_wealth", {"monthly_investment": 3000, "annual_return_pct": 12, "years": 3}),
        says("You will have ₹9,99,999."), says("Fine, ₹8,88,888 then."),
    ], [])
    r = assistant.ask(db, user.id, "3000 for 3 years", "en-IN", client, NOW)
    assert r.used_template and "1,30,522.94" in r.text.replace("130,522.94", "1,30,522.94")


def test_cut_off_reply_is_not_shown(db, user):
    r = assistant.ask(db, user.id, "hi", "en-IN", client_for([says("You sp", done_reason="length")], []), NOW)
    assert r.used_template


@pytest.mark.parametrize("response", [httpx.Response(404, json={"error": "model not found"}),
                                      httpx.Response(500, text="crashed"), httpx.Response(200, text="nope")])
def test_failures_are_reported_as_unavailable(response):
    with pytest.raises(OllamaUnavailable):
        client_for([response], []).create("s", [], [{"role": "user", "content": "hi"}])


def test_not_running_is_reported_and_warm_up_does_not_crash():
    def refuse(request):
        raise httpx.ConnectError("refused")
    c = OllamaClient("http://x", "m", httpx.Client(base_url="http://x", transport=httpx.MockTransport(refuse)))
    with pytest.raises(OllamaUnavailable):
        c.create("s", [], [])
    c.warm_up()


def test_warm_up_uses_the_same_context_size_as_questions():
    calls = []
    c = client_for([httpx.Response(200, json={}), says("hi")], calls)
    c.warm_up()
    c.create("s", [], [{"role": "user", "content": "hi"}])
    assert calls[0]["options"]["num_ctx"] == calls[1]["options"]["num_ctx"]


def test_provider_setting_picks_the_client(monkeypatch):
    monkeypatch.setattr(assistant, "_client", None)
    monkeypatch.setattr(get_settings(), "assistant_provider", "ollama")
    assert isinstance(assistant.get_client(), OllamaClient)


# ------------------------------------------------ arguments from small models


def test_clean_args_repairs_common_mistakes():
    assert tools.clean_args("get_spending_summary", {"timeframe": "today", "merchants": "None", "x": 1}) == {
        "timeframe": "today", "category": None, "merchants": None}
    assert tools.clean_args("get_spending_summary", {
        "timeframe": "today", "category": "null", "merchants": "swiggy"})["merchants"] == ["swiggy"]
    assert tools.clean_args("get_spending_summary", {"timeframe": "today", "merchants": ["None"]})["merchants"] is None
    a = tools.clean_args("simulate_emi_prepayment", {"loan_name": "home", "tenure_months": "60.0",
                                                     "extra_monthly_payment": "₹3,000"})
    assert a["extra_monthly_payment"] == 3000 and a["tenure_months"] == 60 and a["principal"] is None


@pytest.mark.parametrize("name,args,message", [
    ("get_spending_summary", {"timeframe": "yesterdayish"}, "timeframe must be one of"),
    ("get_spending_summary", {"timeframe": "today", "category": "Rent"}, "category must be one of"),
    ("simulate_sip_wealth", {"monthly_investment": 1000, "years": 3}, "annual_return_pct is required"),
    ("simulate_sip_wealth", {"monthly_investment": "some", "annual_return_pct": 12, "years": 3}, "must be a number"),
    ("simulate_sip_wealth", {"monthly_investment": True, "annual_return_pct": 12, "years": 3}, "must be number"),
    ("simulate_emi_prepayment", {"extra_monthly_payment": 1, "tenure_months": 6.5}, "must be integer or null"),
    ("transfer_money", {}, "Unknown tool"),
])
def test_bad_arguments_go_back_to_the_model_as_errors(db, user, name, args, message):
    result, content, is_error = tools.execute(db, user.id, name, args, NOW)
    assert result is None and is_error and message in content
