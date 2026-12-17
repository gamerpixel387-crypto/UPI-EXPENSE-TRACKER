"""ORM models.

Amounts are NUMERIC(14,2), never float. Every ledger write happens inside one
DB transaction (see ingestion/service.py), and duplicates are blocked by unique
constraints as well as by application logic, so a race cannot double-count.
"""

from __future__ import annotations

from datetime import date, datetime
from decimal import Decimal

from sqlalchemy import (
    Boolean,
    CheckConstraint,
    Date,
    DateTime,
    ForeignKey,
    Index,
    Integer,
    Numeric,
    String,
    Text,
    UniqueConstraint,
    text,
)
from sqlalchemy.orm import Mapped, mapped_column, relationship

from app.db import Base
from app.timeutil import utcnow

Money = Numeric(14, 2)

CATEGORIES = (
    "Food & Dining",
    "Commute/Fuel",
    "Groceries",
    "Bills & Utilities",
    "Shopping/Impulse",
    "EMI/Loans",
    "Transfers",
    "Other",
)

SUBSCRIPTION_STATUSES = (
    "none",            # never subscribed
    "pending_mandate", # subscription created, waiting for the Rs 1 UPI AutoPay auth
    "trial",           # mandate authorised, 7-day trial running
    "active",          # recurring charge succeeded
    "past_due",        # a renewal charge failed; Razorpay is retrying
    "cancelled",       # user cancelled; access continues until access_until
    "expired",         # no access
)


class User(Base):
    __tablename__ = "users"

    id: Mapped[int] = mapped_column(primary_key=True)
    phone: Mapped[str] = mapped_column(String(15), unique=True)  # +91XXXXXXXXXX
    preferred_language: Mapped[str] = mapped_column(String(10), default="en-IN")
    monthly_income: Mapped[Decimal | None] = mapped_column(Money)
    subscription_status: Mapped[str] = mapped_column(String(20), default="none")
    trial_end_date: Mapped[datetime | None] = mapped_column(DateTime)
    trial_used_at: Mapped[datetime | None] = mapped_column(DateTime)  # the Rs 1 trial is once per user
    current_period_end: Mapped[datetime | None] = mapped_column(DateTime)
    access_until: Mapped[datetime | None] = mapped_column(DateTime)
    autopay_mandate_id: Mapped[str | None] = mapped_column(String(64), unique=True)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow)

    transactions: Mapped[list[Transaction]] = relationship(back_populates="user")

    __table_args__ = (
        CheckConstraint(
            "subscription_status IN ("
            + ",".join(f"'{s}'" for s in SUBSCRIPTION_STATUSES)
            + ")",
            name="ck_users_subscription_status",
        ),
        # Never give a deleted user's id to someone new (PostgreSQL never does).
        {"sqlite_autoincrement": True},
    )


class OtpChallenge(Base):
    """One sign-in code sent to a phone. Deleted after a day. See app/auth.py."""

    __tablename__ = "otp_challenges"

    id: Mapped[int] = mapped_column(primary_key=True)
    phone: Mapped[str] = mapped_column(String(15))
    ip: Mapped[str] = mapped_column(String(45))
    salt: Mapped[str] = mapped_column(String(32))
    code_hash: Mapped[str] = mapped_column(String(128))
    attempts: Mapped[int] = mapped_column(Integer, default=0)
    expires_at: Mapped[datetime] = mapped_column(DateTime)
    consumed_at: Mapped[datetime | None] = mapped_column(DateTime)
    created_at: Mapped[datetime] = mapped_column(DateTime)
    # The phone's own ids for asking for this code and for using it, to recognise a resend.
    request_id: Mapped[str | None] = mapped_column(String(64))
    verify_id: Mapped[str | None] = mapped_column(String(64))

    __table_args__ = (
        Index("ix_otp_phone_time", "phone", "created_at"),
        Index("ix_otp_ip_time", "ip", "created_at"),
    )


class UsedTrial(Base):
    """A deleted account's phone number had the Rs 1 trial. Erased after two years. See app/trials.py."""

    __tablename__ = "used_trials"

    phone_hash: Mapped[str] = mapped_column(String(64), primary_key=True)
    used_on: Mapped[date] = mapped_column(Date)


class UserSession(Base):
    """A signed-in device. Holds only a hash of its token."""

    __tablename__ = "user_sessions"

    id: Mapped[int] = mapped_column(primary_key=True)
    user_id: Mapped[int] = mapped_column(ForeignKey("users.id", ondelete="CASCADE"), index=True)
    token_hash: Mapped[str] = mapped_column(String(64), unique=True)
    created_at: Mapped[datetime] = mapped_column(DateTime)
    last_used_at: Mapped[datetime] = mapped_column(DateTime)
    expires_at: Mapped[datetime] = mapped_column(DateTime)


class DeletedSession(Base):
    """A device that was signed in to an account when it was deleted. See app/accounts.py.

    Only the hash of its random token, with no link to the person, until the token
    would have expired anyway.
    """

    __tablename__ = "deleted_sessions"

    token_hash: Mapped[str] = mapped_column(String(64), primary_key=True)
    expires_at: Mapped[datetime] = mapped_column(DateTime)


class Transaction(Base):
    __tablename__ = "transactions"

    id: Mapped[int] = mapped_column(primary_key=True)
    user_id: Mapped[int] = mapped_column(ForeignKey("users.id", ondelete="CASCADE"))
    amount: Mapped[Decimal] = mapped_column(Money)
    type: Mapped[str] = mapped_column(String(6))  # DEBIT / CREDIT
    merchant_name: Mapped[str | None] = mapped_column(String(120))
    upi_vpa: Mapped[str | None] = mapped_column(String(120))
    upi_ref: Mapped[str | None] = mapped_column(String(40))  # UTR / RRN, 12 digits for UPI
    bank_account_last4: Mapped[str | None] = mapped_column(String(4))
    category: Mapped[str] = mapped_column(String(32), default="Other")
    source: Mapped[str] = mapped_column(String(12))  # NOTIFICATION / AA / MANUAL
    seen_in_notification: Mapped[bool] = mapped_column(Boolean, default=False)
    seen_in_aa: Mapped[bool] = mapped_column(Boolean, default=False)
    timestamp: Mapped[datetime] = mapped_column(DateTime)  # naive UTC
    note: Mapped[str | None] = mapped_column(Text)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow)

    user: Mapped[User] = relationship(back_populates="transactions")

    __table_args__ = (
        CheckConstraint("amount > 0", name="ck_transactions_amount_positive"),
        CheckConstraint("type IN ('DEBIT','CREDIT')", name="ck_transactions_type"),
        CheckConstraint("source IN ('NOTIFICATION','AA','MANUAL')", name="ck_transactions_source"),
        # A UPI reference is unique per payer; this is the hard dedup backstop.
        UniqueConstraint("user_id", "upi_ref", "type", name="uq_transactions_user_ref_type"),
        Index("ix_transactions_user_time", "user_id", "timestamp"),
    )


class PaymentReport(Base):
    """The phone's own id for each payment it sent, so that sending it again changes nothing.

    Not a column on the transaction: a typed-in payment and an alert can become one row.
    """

    __tablename__ = "payment_reports"

    user_id: Mapped[int] = mapped_column(ForeignKey("users.id", ondelete="CASCADE"), primary_key=True)
    client_id: Mapped[str] = mapped_column(String(64), primary_key=True)
    transaction_id: Mapped[int] = mapped_column(
        ForeignKey("transactions.id", ondelete="CASCADE"), index=True)


class Budget(Base):
    __tablename__ = "budgets"

    id: Mapped[int] = mapped_column(primary_key=True)
    user_id: Mapped[int] = mapped_column(ForeignKey("users.id", ondelete="CASCADE"))
    period: Mapped[str] = mapped_column(String(8))  # DAILY / WEEKLY / MONTHLY
    category: Mapped[str | None] = mapped_column(String(32))  # NULL = overall limit
    limit_amount: Mapped[Decimal] = mapped_column(Money)
    alert_threshold_pct: Mapped[int] = mapped_column(Integer, default=80)

    __table_args__ = (
        CheckConstraint("limit_amount > 0", name="ck_budgets_limit_positive"),
        CheckConstraint(
            "alert_threshold_pct BETWEEN 1 AND 100", name="ck_budgets_threshold_range"
        ),
        CheckConstraint("period IN ('DAILY','WEEKLY','MONTHLY')", name="ck_budgets_period"),
        UniqueConstraint("user_id", "period", "category", name="uq_budgets_user_period_cat"),
        # That one treats every NULL category as different, so overall limits need their own.
        Index("uq_budgets_user_period_overall", "user_id", "period", unique=True,
              sqlite_where=text("category IS NULL"), postgresql_where=text("category IS NULL")),
    )


class LoanOrDue(Base):
    __tablename__ = "loans_and_dues"

    id: Mapped[int] = mapped_column(primary_key=True)
    user_id: Mapped[int] = mapped_column(ForeignKey("users.id", ondelete="CASCADE"))
    loan_type: Mapped[str] = mapped_column(String(40))  # HOME / PERSONAL / CAR / CREDIT_CARD / SUBSCRIPTION
    name: Mapped[str] = mapped_column(String(80))
    principal_remaining: Mapped[Decimal] = mapped_column(Money, default=Decimal("0"))
    interest_rate_pa: Mapped[Decimal] = mapped_column(Numeric(6, 3), default=Decimal("0"))
    emi_amount: Mapped[Decimal] = mapped_column(Money)
    due_day_of_month: Mapped[int] = mapped_column(Integer)
    end_date: Mapped[date | None] = mapped_column(Date)

    __table_args__ = (
        CheckConstraint("due_day_of_month BETWEEN 1 AND 31", name="ck_loans_due_day"),
    )


class AssistantUsage(Base):
    """Per-day voice query count, for the free-tier allowance."""

    __tablename__ = "assistant_usage"

    id: Mapped[int] = mapped_column(primary_key=True)
    user_id: Mapped[int] = mapped_column(ForeignKey("users.id", ondelete="CASCADE"))
    ist_date: Mapped[date] = mapped_column(Date)
    count: Mapped[int] = mapped_column(Integer, default=0)

    __table_args__ = (UniqueConstraint("user_id", "ist_date", name="uq_usage_user_date"),)


class WebhookEvent(Base):
    """Every processed Razorpay webhook, keyed by its event id, for idempotency."""

    __tablename__ = "webhook_events"

    id: Mapped[int] = mapped_column(primary_key=True)
    event_id: Mapped[str] = mapped_column(String(64), unique=True)
    event_type: Mapped[str] = mapped_column(String(64))
    user_id: Mapped[int | None] = mapped_column(ForeignKey("users.id", ondelete="SET NULL"))
    outcome: Mapped[str] = mapped_column(String(120))
    received_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow)
