import json
from datetime import timedelta
from decimal import Decimal
from types import SimpleNamespace

import pytest

from app.ai import assistant, tools
from app.ai.grounding import collect_allowed, extract_numbers, ungrounded_numbers
from app.models import LoanOrDue, Transaction
from tests.conftest import NOW

D = Decimal

# ------------------------------------------------------------- grounding


@pytest.mark.parametrize("text,expected", [
    ("You spent ₹4,200 across 14 orders", [D("4200"), D("14")]),
    ("about 1.31 lakh", [D("131000.00")]),
    ("₹1,30,523 total", [D("130523")]),
    ("saves 2.5 crore", [D("25000000.0")]),
    ("₹500 left today", [D("500")]),
    ("12% a year", [D("12")]),
    ("3k per month", [D("3000")]),
    ("₹३,००० बचेंगे", [D("3000")]),
    ("1.5 लाख", [D("150000.0")]),
    ("by 2038-01-14", [D("2038"), D("01"), D("14")]),
    ("No numbers here.", []),
])
def test_extract_numbers(text, expected):
    assert extract_numbers(text) == expected


def test_collect_allowed_walks_nested_results():
    allowed = collect_allowed([{"a": 1, "b": [2.5, {"c": "due 2027-01-05"}], "flag": True,
                                "none": None}])
    assert {D("1"), D("2.5"), D("2027"), D("5")} <= allowed
    assert D("1") in allowed


def test_grounded_reply_passes_with_spoken_rounding():
    result = {"maturity_value": 130522.94, "invested_amount": 108000.0}
    assert ungrounded_numbers("It could grow to about 1.31 lakh on ₹1,08,000 invested",
                              [result], "if I invest 3000 for 3 years") == []


def test_invented_arithmetic_is_caught():
    result = {"total_spent": 4200.0, "transaction_count": 14}
    # 4200 / 14 = 300 is maths the model was not allowed to do.
    assert ungrounded_numbers("₹4,200 over 14 orders, about ₹300 each", [result], "") == [D("300")]


def test_numbers_from_user_question_and_small_counts_are_allowed():
    assert ungrounded_numbers("Diverting ₹3,000 for 3 years", [], "divert 3000") == []


def test_zero_source_never_matches_nonzero():
    assert ungrounded_numbers("₹50", [{"x": 0}], "") == [D("50")]


# ------------------------------------------------------------------ tools


def test_tool_schemas_are_strict():
    for t in tools.TOOLS:
        schema = t["input_schema"]
        assert t["strict"] is True and schema["additionalProperties"] is False
        assert set(schema["required"]) == set(schema["properties"])


@pytest.fixture()
def seeded(db, user):
    db.add_all([
        Transaction(user_id=user.id, amount=D("450"), type="DEBIT", merchant_name="Swiggy",
                    category="Food & Dining", source="NOTIFICATION", timestamp=NOW - timedelta(hours=2)),
        Transaction(user_id=user.id, amount=D("250"), type="DEBIT", merchant_name="Zomato",
                    category="Food & Dining", source="AA", timestamp=NOW - timedelta(days=3)),
        LoanOrDue(user_id=user.id, loan_type="HOME", name="Home loan",
                  principal_remaining=D("1000000"), interest_rate_pa=D("8.5"),
                  emi_amount=D("8678.24"), due_day_of_month=5),
        LoanOrDue(user_id=user.id, loan_type="PERSONAL", name="Personal loan",
                  principal_remaining=D("100000"), interest_rate_pa=D("12"),
                  emi_amount=D("5000"), due_day_of_month=10),
    ])
    db.commit()
    return user


def test_run_tool_spending(db, seeded):
    r = tools.run_tool(db, seeded.id, "get_spending_summary",
                       {"timeframe": "this_month", "category": None,
                        "merchants": ["swiggy", "zomato"]}, NOW)
    assert r["total_spent"] == 700.0


def test_run_tool_prepayment_on_saved_loan(db, seeded):
    r = tools.run_tool(db, seeded.id, "simulate_emi_prepayment",
                       {"loan_name": "home", "principal": None, "annual_rate": None,
                        "tenure_months": None, "extra_monthly_payment": 3000}, NOW)
    assert r["loan_name"] == "Home loan"
    assert r["original_tenure_months"] == 240 and r["new_tenure_months"] == 133


def test_run_tool_prepayment_hypothetical_and_missing_args(db, seeded):
    r = tools.run_tool(db, seeded.id, "simulate_emi_prepayment",
                       {"loan_name": None, "principal": 500000, "annual_rate": 10.5,
                        "tenure_months": 60, "extra_monthly_payment": 0}, NOW)
    assert r["months_saved"] == 0
    _, msg, err = tools.execute(db, seeded.id, "simulate_emi_prepayment",
                                {"loan_name": None, "principal": 1, "annual_rate": None,
                                 "tenure_months": None, "extra_monthly_payment": 1}, NOW)
    assert err and "annual_rate" in msg


def test_loan_lookup_errors(db, seeded):
    _, msg, err = tools.execute(db, seeded.id, "simulate_emi_prepayment",
                                {"loan_name": "car", "principal": None, "annual_rate": None,
                                 "tenure_months": None, "extra_monthly_payment": 1}, NOW)
    assert err and "No saved loan" in msg and "Home loan" in msg
    _, msg, err = tools.execute(db, seeded.id, "simulate_emi_prepayment",
                                {"loan_name": "loan", "principal": None, "annual_rate": None,
                                 "tenure_months": None, "extra_monthly_payment": 1}, NOW)
    assert err and "several loans" in msg


def test_run_tool_budget_uses_saved_income_and_emis(db, seeded):
    r = tools.run_tool(db, seeded.id, "calculate_budget_allocation",
                       {"monthly_income": None, "fixed_emis": None}, NOW)
    assert r["monthly_income"] == 80000.0 and r["needs"]["emis"] == 13678.24
    r = tools.run_tool(db, seeded.id, "calculate_budget_allocation",
                       {"monthly_income": 50000, "fixed_emis": 0}, NOW)
    assert r["wants"] == 15000.0


def test_budget_tool_without_saved_income(db, seeded):
    seeded.monthly_income = None
    db.commit()
    _, msg, err = tools.execute(db, seeded.id, "calculate_budget_allocation",
                                {"monthly_income": None, "fixed_emis": 0}, NOW)
    assert err and "income" in msg


def test_run_tool_sip_dues_and_unknown(db, seeded):
    sip = tools.run_tool(db, seeded.id, "simulate_sip_wealth",
                         {"monthly_investment": 3000, "annual_return_pct": 12, "years": 3}, NOW)
    assert sip["maturity_value"] == 130522.94
    dues = tools.run_tool(db, seeded.id, "get_upcoming_dues", {}, NOW)
    assert dues["total_monthly_interest"] == 8083.33  # 7083.33 + 1000
    result, msg, err = tools.execute(db, seeded.id, "transfer_money", {}, NOW)
    assert result is None and err and "Unknown tool" in msg


def test_execute_returns_json_for_model(db, seeded):
    result, content, err = tools.execute(db, seeded.id, "simulate_sip_wealth",
                                         {"monthly_investment": 1000, "annual_return_pct": 0,
                                          "years": 1}, NOW)
    assert not err and json.loads(content) == result


# -------------------------------------------------------------- assistant


def text_block(t):
    return SimpleNamespace(type="text", text=t)


def tool_block(id_, name, inp):
    return SimpleNamespace(type="tool_use", id=id_, name=name, input=inp)


def resp(stop, *blocks):
    return SimpleNamespace(stop_reason=stop, content=list(blocks))


class FakeClient:
    def __init__(self, responses):
        self._responses = list(responses)
        self.calls = []
        self.beta = SimpleNamespace(messages=SimpleNamespace(create=self._create))

    def _create(self, **kwargs):
        self.calls.append(json.loads(json.dumps(kwargs["messages"], default=lambda o: o.__dict__)))
        self.kwargs = kwargs
        return self._responses.pop(0)


SPEND_CALL = tool_block("t1", "get_spending_summary",
                        {"timeframe": "this_month", "category": None,
                         "merchants": ["swiggy", "zomato"]})


def test_assistant_happy_path(db, seeded):
    client = FakeClient([
        resp("tool_use", SPEND_CALL),
        resp("end_turn", text_block("Is mahine Swiggy aur Zomato par ₹700 kharch hue.")),
    ])
    r = assistant.ask(db, seeded.id, "Swiggy Zomato pe kitna kharcha?", "hi-IN", client, NOW)
    assert r.grounded and not r.used_template
    assert r.cards[0]["tool"] == "get_spending_summary" and r.cards[0]["data"]["total_spent"] == 700.0
    # Tool results go back in one user message, with the tool_use id echoed.
    tool_msg = client.calls[1][-1]
    assert tool_msg["role"] == "user" and tool_msg["content"][0]["tool_use_id"] == "t1"
    assert client.kwargs["fallbacks"] == "default" and client.kwargs["tools"] is tools.TOOLS
    assert "reply language: hi-IN" in client.calls[0][0]["content"]


def test_assistant_rewrites_ungrounded_reply(db, seeded):
    client = FakeClient([
        resp("tool_use", SPEND_CALL),
        resp("end_turn", text_block("₹700 across 2 orders, so about ₹350 per order.")),
        resp("end_turn", text_block("You spent ₹700 across 2 orders.")),
    ])
    r = assistant.ask(db, seeded.id, "food spend?", "en-IN", client, NOW)
    assert r.text == "You spent ₹700 across 2 orders." and r.grounded
    assert "350" in client.calls[2][-1]["content"]


def test_assistant_falls_back_to_template_when_rewrite_fails(db, seeded):
    client = FakeClient([
        resp("tool_use", SPEND_CALL),
        resp("end_turn", text_block("About ₹350 per order.")),
        resp("end_turn", text_block("Still ₹351 each.")),
    ])
    r = assistant.ask(db, seeded.id, "food spend?", "en-IN", client, NOW)
    assert r.used_template and not r.grounded
    assert r.text.startswith("You spent ₹700.00 across 2 payments")


def test_assistant_without_tools_cannot_invent_figures(db, seeded):
    client = FakeClient([
        resp("end_turn", text_block("You'll save ₹9,999 easily.")),
        resp("end_turn", text_block("Maybe ₹8,888.")),
    ])
    r = assistant.ask(db, seeded.id, "how much will I save?", "en-IN", client, NOW)
    assert r.used_template and "only give figures" in r.text


def test_assistant_plain_answer_without_numbers(db, seeded):
    client = FakeClient([resp("end_turn", text_block(
        "I can't recommend specific funds, but I can simulate a SIP for you."))])
    r = assistant.ask(db, seeded.id, "which mutual fund should I buy?", "en-IN", client, NOW)
    assert r.grounded and r.cards == []


def test_assistant_refusal(db, seeded):
    client = FakeClient([resp("refusal")])
    r = assistant.ask(db, seeded.id, "...", "en-IN", client, NOW)
    assert r.stop_reason == "refusal" and "can't help" in r.text


def test_assistant_tool_error_and_unknown_tool_are_reported(db, seeded):
    client = FakeClient([
        resp("tool_use", tool_block("a", "simulate_emi_prepayment",
                                    {"loan_name": "car", "principal": None, "annual_rate": None,
                                     "tenure_months": None, "extra_monthly_payment": 1}),
             tool_block("b", "delete_account", {})),
        resp("end_turn", text_block("Which loan do you mean?")),
    ])
    r = assistant.ask(db, seeded.id, "prepay car loan", "en-IN", client, NOW)
    results = client.calls[1][-1]["content"]
    assert [x["is_error"] for x in results] == [True, True]
    assert r.text == "Which loan do you mean?" and r.cards == []


def test_assistant_max_rounds(db, seeded):
    client = FakeClient([resp("tool_use", SPEND_CALL)] * assistant.MAX_TOOL_ROUNDS)
    r = assistant.ask(db, seeded.id, "loop", "en-IN", client, NOW)
    assert r.stop_reason == "max_rounds" and r.used_template


def test_template_reply_covers_every_tool(db, seeded):
    cards = [{"tool": name, "data": tools.run_tool(db, seeded.id, name, args, NOW)}
             for name, args in [
                 ("get_spending_summary", {"timeframe": "today", "category": None, "merchants": None}),
                 ("simulate_emi_prepayment", {"loan_name": "home", "principal": None,
                                              "annual_rate": None, "tenure_months": None,
                                              "extra_monthly_payment": 3000}),
                 ("simulate_sip_wealth", {"monthly_investment": 1000, "annual_return_pct": 12,
                                          "years": 1}),
                 ("calculate_budget_allocation", {"monthly_income": 50000, "fixed_emis": 0}),
                 ("get_upcoming_dues", {}),
             ]]
    text = assistant._template_reply(cards)
    assert ungrounded_numbers(text, [c["data"] for c in cards], "") == []
    assert assistant._template_reply([]) == "Here is what I found."
