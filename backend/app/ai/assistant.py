"""Voice assistant orchestration, on Claude or a local Ollama model (ASSISTANT_PROVIDER).

A manual tool loop (rather than the SDK's beta tool runner) because the reply
must pass the number-grounding check before it reaches the user, and the
dispatcher needs the caller's DB session and user id.

Flow: user text -> model picks tools -> backend runs them deterministically ->
model narrates -> grounding check -> (one rewrite if needed) -> reply + cards.
"""

from __future__ import annotations

import logging
from dataclasses import dataclass, field
from datetime import datetime
from typing import Any

import anthropic
from sqlalchemy.orm import Session

from app.ai import tools as ai_tools
from app.ai.grounding import ungrounded_numbers
from app.ai.ollama import OllamaClient
from app.ai.prompts import REGROUND_NOTE, SYSTEM_PROMPT, user_turn
from app.config import get_settings
from app.timeutil import to_ist, utcnow

log = logging.getLogger(__name__)

MAX_TOOL_ROUNDS = 5
FALLBACK_BETA = "server-side-fallback-2026-07-01"


@dataclass
class AssistantReply:
    text: str
    cards: list[dict[str, Any]] = field(default_factory=list)
    grounded: bool = True
    used_template: bool = False
    stop_reason: str | None = None


class AssistantNotConfigured(RuntimeError):
    """No Claude key and no `ant auth login` sign-in on this machine."""


_client: anthropic.Anthropic | OllamaClient | None = None


def get_client() -> anthropic.Anthropic | OllamaClient:
    global _client
    if _client is None and get_settings().assistant_provider == "ollama":
        _client = OllamaClient(get_settings().ollama_base_url, get_settings().ollama_model)
    if _client is None:
        # A key from backend/.env must be passed on: settings do not export it to the
        # environment. Without one the SDK uses ANTHROPIC_API_KEY or an `ant auth login` profile.
        client = anthropic.Anthropic(api_key=get_settings().anthropic_api_key or None)
        if not (client.api_key or client.auth_token or client.credentials):
            raise AssistantNotConfigured  # not cached: signing in later needs no restart
        _client = client
    return _client


def _create(client: Any, messages: list[dict[str, Any]]):
    if isinstance(client, OllamaClient):
        return client.create(SYSTEM_PROMPT, ai_tools.TOOLS, messages)
    s = get_settings()
    return client.beta.messages.create(
        model=s.anthropic_model,
        max_tokens=4096,
        system=SYSTEM_PROMPT,
        tools=ai_tools.TOOLS,
        messages=messages,
        output_config={"effort": s.anthropic_effort},
        # If a safety classifier declines, the API retries on a fallback model
        # inside the same call instead of returning an empty answer.
        betas=[FALLBACK_BETA],
        fallbacks="default",
        cache_control={"type": "ephemeral"},
    )


def _text_of(response: Any) -> str:
    return " ".join(b.text for b in response.content if b.type == "text").strip()


def _template_reply(cards: list[dict[str, Any]]) -> str:
    """Deterministic fallback narration built only from tool results."""
    parts = []
    for card in cards:
        d, tool = card["data"], card["tool"]
        if tool == "get_spending_summary":
            parts.append(f"You spent ₹{d['total_spent']:,.2f} across "
                         f"{d['transaction_count']} payments ({d['timeframe'].replace('_', ' ')}).")
        elif tool in ("simulate_emi_prepayment",):
            parts.append(f"Paying ₹{d['extra_monthly_payment']:,.2f} extra each month saves "
                         f"₹{d['interest_saved']:,.2f} in interest and {d['months_saved']} months; "
                         f"debt-free by {d['new_debt_free_date']}.")
        elif tool == "simulate_sip_wealth":
            parts.append(f"Investing ₹{d['monthly_investment']:,.2f} a month could grow to "
                         f"₹{d['maturity_value']:,.2f} in {d['years']:g} years at an assumed "
                         f"{d['annual_return_pct']:g}% a year. Returns are not guaranteed.")
        elif tool == "calculate_budget_allocation":
            parts.append(f"Needs ₹{d['needs']['total']:,.2f}, wants ₹{d['wants']:,.2f}, "
                         f"savings ₹{d['savings_and_investments']:,.2f}.")
        elif tool == "get_upcoming_dues":
            parts.append(f"You pay ₹{d['total_monthly_emi']:,.2f} in EMIs a month, of which "
                         f"₹{d['total_monthly_interest']:,.2f} is interest this month.")
    return " ".join(parts) or "Here is what I found."


def ask(db: Session, user_id: int, text: str, language: str,
        client: Any | None = None, now: datetime | None = None) -> AssistantReply:
    client = client or get_client()
    now = now or utcnow()
    messages: list[dict[str, Any]] = [
        {"role": "user", "content": user_turn(text, language, to_ist(now).date().isoformat())}
    ]
    cards: list[dict[str, Any]] = []

    response = None
    for _ in range(MAX_TOOL_ROUNDS):
        response = _create(client, messages)
        if response.stop_reason == "refusal":
            return AssistantReply(
                "Sorry, I can't help with that one. I can answer questions about your "
                "spending, budgets, loans and savings simulations.",
                cards, True, False, "refusal")
        if response.stop_reason != "tool_use":
            break

        # Append the assistant turn unchanged (thinking blocks included), then
        # every tool result in a single user message.
        messages.append({"role": "assistant", "content": response.content})
        results = []
        for block in response.content:
            if block.type != "tool_use":
                continue
            if block.name not in ai_tools.TOOL_NAMES:
                result, content, is_error = None, f"Error: unknown tool {block.name}", True
            else:
                result, content, is_error = ai_tools.execute(db, user_id, block.name,
                                                             dict(block.input), now)
            if result is not None:
                cards.append({"tool": block.name, "data": result})
            results.append({"type": "tool_result", "tool_use_id": block.id,
                            "content": content, "is_error": is_error})
        messages.append({"role": "user", "content": results})
    else:
        log.warning("assistant hit MAX_TOOL_ROUNDS for user %s", user_id)
        return AssistantReply(_template_reply(cards), cards, True, True, "max_rounds")

    reply = _text_of(response)
    tool_data = [c["data"] for c in cards]
    bad = ungrounded_numbers(reply, tool_data, text)
    if reply and not bad and response.stop_reason == "end_turn":
        return AssistantReply(reply, cards, True, False, response.stop_reason)

    if reply and bad and response.stop_reason == "end_turn":
        log.info("ungrounded numbers %s; asking for a rewrite", bad)
        messages.append({"role": "assistant", "content": response.content})
        messages.append({"role": "user", "content": REGROUND_NOTE.format(
            numbers=", ".join(format(n, "f") for n in bad))})
        retry = _create(client, messages)
        retry_text = _text_of(retry) if retry.stop_reason == "end_turn" else ""
        if retry_text and not ungrounded_numbers(retry_text, tool_data, text):
            return AssistantReply(retry_text, cards, True, False, retry.stop_reason)

    if not cards and reply and response.stop_reason == "end_turn":
        # No tools ran and the reply still invents figures: drop it entirely.
        return AssistantReply(
            "I can only give figures I've calculated from your records. Could you ask "
            "about your spending, loans, budget or a savings simulation?",
            cards, False, True, response.stop_reason)
    return AssistantReply(_template_reply(cards), cards, False, True, response.stop_reason)
