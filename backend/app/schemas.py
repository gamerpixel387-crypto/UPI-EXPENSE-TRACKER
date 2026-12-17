from datetime import datetime
from decimal import Decimal
from typing import Annotated, Literal

from pydantic import BaseModel, Field, field_validator

from app.models import CATEGORIES

Source = Literal["NOTIFICATION", "AA", "MANUAL"]
TxnType = Literal["DEBIT", "CREDIT"]
Period = Literal["DAILY", "WEEKLY", "MONTHLY"]


# Made by the phone once per action and repeated on every retry. When an answer is lost,
# the request is sent again, and Android's network library even does that by itself.
ClientId = Annotated[str, Field(pattern=r"^[A-Za-z0-9-]{16,64}$")]


class TransactionIn(BaseModel):
    amount: Decimal = Field(gt=0, max_digits=14, decimal_places=2)
    type: TxnType = "DEBIT"
    merchant_name: str | None = Field(default=None, max_length=120)
    upi_vpa: str | None = Field(default=None, max_length=120)
    upi_ref: str | None = Field(default=None, max_length=40)
    bank_account_last4: str | None = Field(default=None, pattern=r"^\d{4}$")
    timestamp: datetime
    source: Source
    category: str | None = None
    note: str | None = Field(default=None, max_length=500)
    client_id: ClientId | None = None

    @field_validator("category")
    @classmethod
    def _known_category(cls, v: str | None) -> str | None:
        if v is not None and v not in CATEGORIES:
            raise ValueError(f"category must be one of {CATEGORIES}")
        return v

    @field_validator("upi_ref")
    @classmethod
    def _clean_ref(cls, v: str | None) -> str | None:
        v = (v or "").strip()
        return v or None


class TransactionOut(BaseModel):
    model_config = {"from_attributes": True}

    id: int
    amount: Decimal
    type: str
    merchant_name: str | None
    upi_vpa: str | None
    upi_ref: str | None
    bank_account_last4: str | None
    category: str
    source: str
    timestamp: datetime


class IngestResult(BaseModel):
    status: Literal["created", "merged", "duplicate"]
    transaction: TransactionOut


class BudgetIn(BaseModel):
    period: Period
    limit_amount: Decimal = Field(gt=0, max_digits=14, decimal_places=2)
    category: str | None = None
    alert_threshold_pct: int = Field(default=80, ge=1, le=100)

    @field_validator("category")
    @classmethod
    def _known_category(cls, v: str | None) -> str | None:
        if v is not None and v not in CATEGORIES:
            raise ValueError(f"category must be one of {CATEGORIES}")
        return v


class LoanIn(BaseModel):
    loan_type: str = Field(max_length=40)
    name: str = Field(max_length=80)
    principal_remaining: Decimal = Field(ge=0, max_digits=14, decimal_places=2)
    interest_rate_pa: Decimal = Field(ge=0, le=60)
    emi_amount: Decimal = Field(gt=0, max_digits=14, decimal_places=2)
    due_day_of_month: int = Field(ge=1, le=31)


class OtpRequest(BaseModel):
    phone: str = Field(max_length=20)
    client_id: ClientId | None = None


class OtpVerify(BaseModel):
    phone: str = Field(max_length=20)
    code: str = Field(max_length=10)
    client_id: ClientId | None = None


class ProfileIn(BaseModel):
    """Only the fields that are sent are changed."""

    preferred_language: str | None = Field(default=None, pattern=r"^[a-z]{2}-IN$")
    monthly_income: Decimal | None = Field(default=None, ge=0, max_digits=14, decimal_places=2)


class AssistantQuery(BaseModel):
    text: str = Field(min_length=1, max_length=1000)
    language: str | None = None
