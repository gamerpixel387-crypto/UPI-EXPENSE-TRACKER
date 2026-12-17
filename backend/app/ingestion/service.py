"""Ledger writes with cross-source deduplication.

The same UPI payment can reach us up to three times: the phone's UPI-app
notification (instant), the Account Aggregator statement sync (hours later),
and a manual entry. Rules, in order:

1. Exact: same user + same UPI reference (UTR/RRN) + same direction is the
   same payment. A DB unique constraint backs this up against races.
2. Fuzzy (only when a reference is missing on either side): same amount and
   direction, timestamps within ``dedup_window_minutes``, compatible account
   last-4, and the candidate has not already been matched by a record from the
   incoming source. That last rule stops two genuine Rs 20 chai payments a few
   minutes apart from collapsing into one: each AA line can absorb at most one
   notification, and vice versa.
3. The phone sends again whatever it got no answer for. A repeated ``client_id`` is
   the same report, even without a reference.
4. Manual entries are never fuzzily merged into existing rows (the user may
   really have paid twice), but a later AA/notification record can absorb one.

When AA confirms a record, AA's timestamp and reference win: it is the bank's
book of record.
"""

from __future__ import annotations

from datetime import timedelta
from decimal import Decimal

from sqlalchemy import select, update
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.config import get_settings
from app.ingestion.categorizer import categorize
from app.models import PaymentReport, Transaction, User
from app.schemas import TransactionIn
from app.timeutil import to_naive_utc


def _seen_flag(source: str) -> str | None:
    return {"NOTIFICATION": "seen_in_notification", "AA": "seen_in_aa"}.get(source)


def _find_exact(db: Session, user_id: int, data: TransactionIn) -> Transaction | None:
    found = None
    if data.upi_ref:
        found = db.scalar(
            select(Transaction).where(
                Transaction.user_id == user_id,
                Transaction.upi_ref == data.upi_ref,
                Transaction.type == data.type,
            )
        )
    if found is None and data.client_id:
        report = db.get(PaymentReport, (user_id, data.client_id))
        found = db.get(Transaction, report.transaction_id) if report else None
    return found


def _remember(db: Session, user_id: int, data: TransactionIn, txn: Transaction) -> None:
    """In the same commit as the payment itself: neither is ever stored without the other."""
    if data.client_id and db.get(PaymentReport, (user_id, data.client_id)) is None:
        db.add(PaymentReport(user_id=user_id, client_id=data.client_id, transaction_id=txn.id))


def _find_fuzzy(db: Session, user_id: int, data: TransactionIn) -> Transaction | None:
    if data.source == "MANUAL":
        return None
    window = timedelta(minutes=get_settings().dedup_window_minutes)
    ts = to_naive_utc(data.timestamp)
    flag = getattr(Transaction, _seen_flag(data.source))  # type: ignore[arg-type]

    candidates = db.scalars(
        select(Transaction).where(
            Transaction.user_id == user_id,
            Transaction.type == data.type,
            Transaction.amount == Decimal(data.amount),
            Transaction.timestamp >= ts - window,
            Transaction.timestamp <= ts + window,
            flag.is_(False),
        )
    ).all()

    def compatible(t: Transaction) -> bool:
        if data.upi_ref and t.upi_ref and data.upi_ref != t.upi_ref:
            return False
        if data.bank_account_last4 and t.bank_account_last4:
            return data.bank_account_last4 == t.bank_account_last4
        return True

    matches = [t for t in candidates if compatible(t)]
    if not matches:
        return None
    return min(matches, key=lambda t: (abs(t.timestamp - ts), t.id))


def _merge(existing: Transaction, data: TransactionIn) -> bool:
    """Fold a duplicate report into the stored row. Returns True if anything changed."""
    changed = False
    flag = _seen_flag(data.source)
    if flag and not getattr(existing, flag):
        setattr(existing, flag, True)
        changed = True

    for field in ("upi_ref", "upi_vpa", "bank_account_last4", "merchant_name"):
        incoming = getattr(data, field)
        if incoming and not getattr(existing, field):
            setattr(existing, field, incoming)
            changed = True

    if data.source == "AA" and existing.source != "AA":
        existing.source = "AA"
        existing.timestamp = to_naive_utc(data.timestamp)
        changed = True

    if existing.category == "Other" and not data.category:
        recat = categorize(existing.merchant_name, existing.upi_vpa)
        if recat != existing.category:
            existing.category = recat
            changed = True
    return changed


def _create(db: Session, user_id: int, data: TransactionIn) -> Transaction:
    txn = Transaction(
        user_id=user_id,
        amount=Decimal(data.amount).quantize(Decimal("0.01")),
        type=data.type,
        merchant_name=data.merchant_name,
        upi_vpa=data.upi_vpa,
        upi_ref=data.upi_ref,
        bank_account_last4=data.bank_account_last4,
        category=data.category or categorize(data.merchant_name, data.upi_vpa),
        source=data.source,
        seen_in_notification=data.source == "NOTIFICATION",
        seen_in_aa=data.source == "AA",
        timestamp=to_naive_utc(data.timestamp),
        note=data.note,
    )
    db.add(txn)
    db.flush()
    return txn


def _one_at_a_time(db: Session, user_id: int) -> None:
    """Make other requests for this user wait until we commit.

    If an alert has no UPI reference, no constraint can match it to the bank's record of
    the same payment. Arriving together, each would find nothing and both would be stored.
    An UPDATE that changes nothing locks the user's row on PostgreSQL, the file on SQLite.
    """
    db.execute(update(User).where(User.id == user_id).values(phone=User.phone)
               .execution_options(synchronize_session=False))


def ingest_transaction(db: Session, user_id: int, data: TransactionIn) -> tuple[str, Transaction]:
    """Insert or reconcile one transaction. Commits. Returns (status, row)."""
    for attempt in range(2):
        try:
            _one_at_a_time(db, user_id)
            existing = _find_exact(db, user_id, data) or _find_fuzzy(db, user_id, data)
            if existing is not None:
                status, txn = "merged" if _merge(existing, data) else "duplicate", existing
            else:
                status, txn = "created", _create(db, user_id, data)
            _remember(db, user_id, data, txn)
            db.commit()
            return status, txn
        except IntegrityError:
            # A concurrent request inserted the same upi_ref first; retry as a merge.
            db.rollback()
            if attempt == 1:
                raise
    raise AssertionError("unreachable")  # pragma: no cover


def ingest_batch(db: Session, user_id: int, items: list[TransactionIn]) -> dict[str, int]:
    counts = {"created": 0, "merged": 0, "duplicate": 0}
    for item in sorted(items, key=lambda i: to_naive_utc(i.timestamp)):
        status, _ = ingest_transaction(db, user_id, item)
        counts[status] += 1
    return counts
