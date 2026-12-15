"""Hybrid categoriser: keyword rules on merchant name and VPA, plus P2P detection.

The rules run first because they are exact and explainable. Anything they miss
falls back to 'Other' (never a guess at 'Shopping/Impulse', which would inflate
the impulse numbers the nudges are built on). A learned classifier can be
plugged in at ``categorize`` once there is labelled data from user corrections.
"""

from __future__ import annotations

import re

RULES: dict[str, tuple[str, ...]] = {
    "Food & Dining": (
        "swiggy", "zomato", "eatsure", "dominos", "domino", "pizza", "mcdonald", "kfc",
        "burger", "starbucks", "cafe", "coffee", "chai", "restaurant", "biryani", "bakery",
        "haldiram", "dunzo daily", "box8", "faasos",
    ),
    "Groceries": (
        "blinkit", "zepto", "bigbasket", "instamart", "dmart", "jiomart", "grofers",
        "more retail", "reliance fresh", "kirana", "supermarket", "milkbasket", "country delight",
    ),
    "Commute/Fuel": (
        "uber", "ola", "rapido", "namma yatri", "metro", "irctc", "redbus", "fastag",
        "indian oil", "iocl", "bharat petroleum", "bpcl", "hpcl", "hp petrol", "petrol",
        "fuel", "parking", "blusmart",
    ),
    "Bills & Utilities": (
        "electricity", "bescom", "tneb", "msedcl", "tata power", "adani electricity",
        "airtel", "jio", "vodafone", "vi prepaid", "bsnl", "act fibernet", "broadband",
        "gas", "indane", "water", "dth", "tata play", "recharge", "bill",
        "netflix", "hotstar", "spotify", "youtube premium", "prime video",
    ),
    "EMI/Loans": (
        "emi", "loan", "bajaj finance", "bajajfinserv", "hdfc credila", "nach", "lending",
        "credit card", "cred", "kreditbee", "moneyview", "home first", "lic premium",
    ),
    "Shopping/Impulse": (
        "amazon", "flipkart", "myntra", "ajio", "meesho", "nykaa", "tata cliq",
        "snapdeal", "lenskart", "decathlon", "croma", "reliance digital", "firstcry",
        "bookmyshow", "district", "pvr", "inox",
    ),
}

# Business VPAs usually carry one of these handles or a merchant-style prefix.
_MERCHANT_VPA_HINTS = re.compile(
    r"(@(paytm|ybl|ibl|axl)[a-z]*$)|(^(q|paytmqr|bharatpe|msw|mab|gpay-)\d*)", re.I
)
# Personal VPAs are often a 10-digit mobile number before the handle.
_MOBILE_VPA = re.compile(r"^[6-9]\d{9}(@|-)", re.I)


def _norm(text: str | None) -> str:
    return re.sub(r"[^a-z0-9 ]+", " ", (text or "").lower()).strip()


def _matches(haystack: str, keyword: str) -> bool:
    return re.search(rf"(^|\s){re.escape(keyword)}(\s|$)", haystack) is not None


def categorize(merchant_name: str | None, upi_vpa: str | None = None) -> str:
    name = _norm(merchant_name)
    vpa_raw = (upi_vpa or "").lower()
    vpa_local = _norm(vpa_raw.split("@")[0])
    haystacks = [h for h in (name, vpa_local) if h]

    for category, keywords in RULES.items():
        for keyword in keywords:
            if any(_matches(h, keyword) for h in haystacks):
                return category

    if vpa_raw and _MOBILE_VPA.match(vpa_raw):
        return "Transfers"
    if vpa_raw and not _MERCHANT_VPA_HINTS.search(vpa_raw) and _looks_like_person(name):
        return "Transfers"
    return "Other"


def _looks_like_person(name: str) -> bool:
    """Two or three alphabetic words with no business words is probably a person."""
    if not name:
        return False
    words = name.split()
    business = {"store", "stores", "mart", "enterprises", "traders", "services", "pvt", "ltd",
                "limited", "shop", "centre", "center", "agency", "hotel", "medical", "pharma"}
    return 1 <= len(words) <= 3 and all(w.isalpha() for w in words) and not business & set(words)
