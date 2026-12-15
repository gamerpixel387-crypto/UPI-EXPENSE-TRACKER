"""Thin Razorpay Subscriptions client + webhook signature check.

Trial mechanics: the subscription is created with ``start_at`` = now + 7 days
and a one-off Rs 1 addon. The UPI AutoPay mandate authorisation collects the
addon immediately; the first Rs 99 plan charge happens at ``start_at``.
Verify this behaviour in Razorpay test mode before launch: mandate rules
(max amount, frequency) are set on the plan and shown to the user by their
UPI app at approval time.
"""

from __future__ import annotations

import hashlib
import hmac
from typing import Any, Protocol

import httpx

API_BASE = "https://api.razorpay.com/v1"


def verify_webhook_signature(body: bytes, signature: str | None, secret: str) -> bool:
    if not signature or not secret:
        return False
    expected = hmac.new(secret.encode(), body, hashlib.sha256).hexdigest()
    return hmac.compare_digest(expected, signature)


class SubscriptionGateway(Protocol):
    def create_subscription(self, *, plan_id: str, start_at: int, total_count: int,
                            trial_amount_paise: int, notes: dict[str, str]) -> dict[str, Any]: ...
    def cancel_subscription(self, subscription_id: str, at_cycle_end: bool) -> dict[str, Any]: ...
    def subscription_status(self, subscription_id: str) -> str: ...


class RazorpayGateway:
    def __init__(self, key_id: str, key_secret: str, client: httpx.Client | None = None) -> None:
        self._http = client or httpx.Client(base_url=API_BASE, auth=(key_id, key_secret), timeout=15)

    def create_subscription(self, *, plan_id: str, start_at: int, total_count: int,
                            trial_amount_paise: int, notes: dict[str, str]) -> dict[str, Any]:
        r = self._http.post("/subscriptions", json={
            "plan_id": plan_id,
            "total_count": total_count,
            "start_at": start_at,
            "customer_notify": 1,
            "notes": notes,
            **({"addons": [{"item": {"name": "7-day trial", "amount": trial_amount_paise,
                                    "currency": "INR"}}]} if trial_amount_paise > 0 else {}),
        })
        r.raise_for_status()
        return r.json()

    def cancel_subscription(self, subscription_id: str, at_cycle_end: bool) -> dict[str, Any]:
        r = self._http.post(f"/subscriptions/{subscription_id}/cancel",
                            json={"cancel_at_cycle_end": 1 if at_cycle_end else 0})
        r.raise_for_status()
        return r.json()

    def subscription_status(self, subscription_id: str) -> str:
        r = self._http.get(f"/subscriptions/{subscription_id}")
        r.raise_for_status()
        return r.json()["status"]
