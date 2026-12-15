"""Account Aggregator (ReBIT FI schema) -> ledger rows.

The AA flow (consent request -> user approves in the AA app -> FI data ready
webhook -> fetch + decrypt) is handled by the AA provider SDK (Setu / Finvu /
OneMoney); this module takes the decrypted deposit-account JSON and turns UPI
lines into ``TransactionIn`` records for the dedup-aware ledger.

Bank narrations differ, e.g.:
    SBI:   UPI/DR/412345678901/SWIGGY/YESB/swiggy@yesbank/Payment
    HDFC:  UPI-SWIGGY-SWIGGY.STORES@ICICI-ICIC0DC0099-412345678901-ORDER
    ICICI: UPI/412345678901/Payment fro/swiggy@icici/ICICI Bank
so fields are picked out by shape (12-digit ref, token containing @) rather
than by position.
"""

from __future__ import annotations

import re
from datetime import datetime
from decimal import Decimal
from typing import Any

from app.schemas import TransactionIn

_REF = re.compile(r"(?<!\d)(\d{12})(?!\d)")
# Hyphen is left out of the local part on purpose: HDFC uses it as a field separator.
_VPA = re.compile(r"[A-Za-z0-9._]{2,256}@[A-Za-z]{2,64}")
_IFSC = re.compile(r"^[A-Z]{4}0[A-Z0-9]{6}$")
_NOISE = {"UPI", "DR", "CR", "P2M", "P2P", "PAYMENT", "PAY", "UPIINTENT", "NA", "COLLECT"}


def parse_upi_narration(narration: str) -> dict[str, str | None]:
    text = narration or ""
    ref = _REF.search(text)
    vpa = _VPA.search(text)
    name = None
    for token in re.split(r"[/\-]", text):
        t = token.strip()
        words = t.upper().split()
        if not t or "@" in t or words[0] in _NOISE or "BANK" in words or _IFSC.match(t.upper()):
            continue
        if any(ch.isdigit() for ch in t):
            continue
        name = t.title()
        break
    return {"upi_ref": ref.group(1) if ref else None,
            "upi_vpa": vpa.group(0).lower() if vpa else None,
            "merchant_name": name}


def _last4(masked: str | None) -> str | None:
    digits = re.sub(r"\D", "", masked or "")
    return digits[-4:] if len(digits) >= 4 else None


def normalise_fi_account(account: dict[str, Any]) -> list[TransactionIn]:
    """One ReBIT ``Account`` object -> UPI transactions (non-UPI lines skipped)."""
    last4 = _last4(account.get("maskedAccNumber"))
    txns = ((account.get("Transactions") or {}).get("Transaction")) or []
    out = []
    for t in txns:
        narration = t.get("narration", "")
        if (t.get("mode") or "").upper() != "UPI" and not narration.upper().startswith("UPI"):
            continue
        parsed = parse_upi_narration(narration)
        ts = datetime.fromisoformat(
            (t.get("transactionTimestamp") or t.get("valueDate")).replace("Z", "+00:00"))
        out.append(TransactionIn(
            amount=Decimal(str(t["amount"])),
            type="CREDIT" if (t.get("type") or "").upper() == "CREDIT" else "DEBIT",
            merchant_name=parsed["merchant_name"],
            upi_vpa=parsed["upi_vpa"],
            upi_ref=parsed["upi_ref"] or (t.get("reference") or None),
            bank_account_last4=last4,
            timestamp=ts,
            source="AA",
        ))
    return out
