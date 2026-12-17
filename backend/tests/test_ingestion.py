import threading
from datetime import datetime, timedelta, timezone
from decimal import Decimal

import pytest
from sqlalchemy import func, select

from app.ingestion.aa import normalise_fi_account, parse_upi_narration
from app.ingestion.categorizer import categorize
from app.ingestion.service import ingest_batch, ingest_transaction
from app.models import Transaction, User
from app.schemas import TransactionIn

T0 = datetime(2026, 12, 14, 8, 0, 0)


def tx(**kw) -> TransactionIn:
    base = {"amount": Decimal("349.00"), "type": "DEBIT", "merchant_name": "Swiggy",
            "timestamp": T0, "source": "NOTIFICATION", "bank_account_last4": "1234"}
    return TransactionIn(**{**base, **kw})


def count(db) -> int:
    return db.scalar(select(func.count(Transaction.id)))


# ------------------------------------------------------------ dedup rules


def test_notification_then_aa_with_same_ref_merges(db, user):
    s1, t1 = ingest_transaction(db, user.id, tx(upi_ref="412345678901"))
    s2, t2 = ingest_transaction(db, user.id, tx(source="AA", upi_ref="412345678901",
                                                timestamp=T0 + timedelta(minutes=3)))
    assert (s1, s2) == ("created", "merged")
    assert t1.id == t2.id and count(db) == 1
    assert t2.source == "AA" and t2.seen_in_aa and t2.seen_in_notification
    assert t2.timestamp == T0 + timedelta(minutes=3)  # bank's timestamp wins


def test_exact_repeat_is_duplicate(db, user):
    ingest_transaction(db, user.id, tx(upi_ref="412345678901"))
    status, _ = ingest_transaction(db, user.id, tx(upi_ref="412345678901"))
    assert status == "duplicate" and count(db) == 1


def test_notification_without_ref_fuzzy_matches_aa_line(db, user):
    ingest_transaction(db, user.id, tx())  # notifications often lack the UTR
    status, t = ingest_transaction(db, user.id, tx(source="AA", upi_ref="412345678901",
                                                   timestamp=T0 + timedelta(minutes=9),
                                                   merchant_name=None))
    assert status == "merged" and count(db) == 1
    assert t.upi_ref == "412345678901" and t.merchant_name == "Swiggy"


def test_two_real_identical_payments_are_not_collapsed(db, user):
    """Two Rs 20 chai payments 4 minutes apart, each seen by notification then AA."""
    a = dict(amount=Decimal("20"), merchant_name="Chai Point")
    ingest_transaction(db, user.id, tx(**a))
    ingest_transaction(db, user.id, tx(**a, timestamp=T0 + timedelta(minutes=4)))
    assert count(db) == 2  # same source never fuzzily merges into itself
    ingest_transaction(db, user.id, tx(**a, source="AA", upi_ref="400000000001",
                                       timestamp=T0 + timedelta(minutes=1)))
    ingest_transaction(db, user.id, tx(**a, source="AA", upi_ref="400000000002",
                                       timestamp=T0 + timedelta(minutes=5)))
    assert count(db) == 2
    refs = set(db.scalars(select(Transaction.upi_ref)).all())
    assert refs == {"400000000001", "400000000002"}


def test_outside_window_is_new_transaction(db, user):
    ingest_transaction(db, user.id, tx())
    status, _ = ingest_transaction(db, user.id, tx(source="AA",
                                                   timestamp=T0 + timedelta(minutes=16)))
    assert status == "created" and count(db) == 2


def test_different_account_is_not_merged(db, user):
    ingest_transaction(db, user.id, tx())
    status, _ = ingest_transaction(db, user.id, tx(source="AA", bank_account_last4="9999"))
    assert status == "created"


def test_conflicting_refs_are_not_merged(db, user):
    ingest_transaction(db, user.id, tx(upi_ref="400000000001"))
    status, _ = ingest_transaction(db, user.id, tx(source="AA", upi_ref="400000000002"))
    assert status == "created"


def test_manual_entry_never_merges_on_insert_but_aa_absorbs_it(db, user):
    ingest_transaction(db, user.id, tx())
    s, _ = ingest_transaction(db, user.id, tx(source="MANUAL"))
    assert s == "created" and count(db) == 2
    s, _ = ingest_transaction(db, user.id, tx(source="AA", upi_ref="400000000003"))
    assert s == "merged" and count(db) == 2


def test_closest_candidate_wins(db, user):
    _, far = ingest_transaction(db, user.id, tx(timestamp=T0 - timedelta(minutes=10)))
    _, near = ingest_transaction(db, user.id, tx(timestamp=T0 + timedelta(minutes=2)))
    _, merged = ingest_transaction(db, user.id, tx(source="AA"))
    assert merged.id == near.id


def test_timezone_aware_input_is_stored_as_utc(db, user):
    ist = timezone(timedelta(hours=5, minutes=30))
    _, t = ingest_transaction(db, user.id, tx(timestamp=datetime(2026, 12, 14, 13, 30, tzinfo=ist)))
    assert t.timestamp == T0


def test_merge_recategorises_when_merchant_learned(db, user):
    _, t = ingest_transaction(db, user.id, tx(merchant_name=None, upi_vpa=None))
    assert t.category == "Other"
    _, t = ingest_transaction(db, user.id, tx(source="AA", merchant_name="Zomato"))
    assert t.category == "Food & Dining"


def test_batch_counts_and_is_order_independent(db, user):
    items = [tx(source="AA", upi_ref="400000000009", timestamp=T0 + timedelta(minutes=1)),
             tx(timestamp=T0)]
    assert ingest_batch(db, user.id, items) == {"created": 1, "merged": 1, "duplicate": 0}


def test_users_are_isolated(db, user):
    from app.models import User
    other = User(phone="9000000000")
    db.add(other)
    db.commit()
    ingest_transaction(db, user.id, tx(upi_ref="412345678901"))
    status, _ = ingest_transaction(db, other.id, tx(upi_ref="412345678901"))
    assert status == "created"


def test_concurrent_insert_of_same_ref_becomes_merge(db, user, monkeypatch):
    """Another worker stores the same notification (same UPI ref) between our
    lookup and our insert. Fuzzy matching must skip it (it was already seen by a
    notification), so our INSERT hits the unique constraint and the retry finds
    it by ref and merges into it instead of erroring or double-counting."""
    from app.ingestion import service

    real_find = service._find_exact
    state = {"raced": False}

    def racing_find(db_, user_id, data):
        if not state["raced"]:
            state["raced"] = True
            other = sessionmaker_for(db_)()
            other.add(Transaction(user_id=user_id, amount=data.amount, type=data.type,
                                  upi_ref=data.upi_ref, source="NOTIFICATION",
                                  seen_in_notification=True,
                                  timestamp=data.timestamp, category="Food & Dining"))
            other.commit()
            other.close()
            return None  # we didn't see it yet
        return real_find(db_, user_id, data)

    monkeypatch.setattr(service, "_find_exact", racing_find)
    status, t = ingest_transaction(db, user.id, tx(upi_ref="412345678901"))
    # The racing row had no merchant; the retry folds ours in (no second row).
    assert status == "merged" and t.merchant_name == "Swiggy"
    assert count(db) == 1


def sessionmaker_for(session):
    from sqlalchemy.orm import sessionmaker
    return sessionmaker(bind=session.get_bind())


def test_schema_validation():
    with pytest.raises(ValueError):
        tx(amount=Decimal("0"))
    with pytest.raises(ValueError):
        tx(category="Gambling")
    with pytest.raises(ValueError):
        tx(bank_account_last4="12a4")
    assert tx(upi_ref="  ").upi_ref is None


# ----------------------------------------------------------- categoriser


@pytest.mark.parametrize("name,vpa,expected", [
    ("Swiggy", "swiggy.stores@axb", "Food & Dining"),
    (None, "zomato-order@ptybl", "Food & Dining"),
    ("Blinkit", None, "Groceries"),
    ("Uber India", None, "Commute/Fuel"),
    ("BESCOM Electricity", None, "Bills & Utilities"),
    ("Bajaj Finance EMI", None, "EMI/Loans"),
    ("Amazon Pay", None, "Shopping/Impulse"),
    ("Rahul Sharma", "9876543210@ybl", "Transfers"),
    ("Priya Nair", "priya.nair@okhdfcbank", "Transfers"),
    ("Sri Balaji Stores", "q123456@ybl", "Other"),
    ("Jiomart", None, "Groceries"),  # not Bills via 'jio'
    ("Colaba Mart", None, "Other"),  # 'ola' inside a word must not match
    (None, None, "Other"),
])
def test_categorize(name, vpa, expected):
    assert categorize(name, vpa) == expected


# -------------------------------------------------------------------- AA


@pytest.mark.parametrize("narration,ref,vpa,name", [
    ("UPI/DR/412345678901/SWIGGY/YESB/swiggy@yesbank/Payment",
     "412345678901", "swiggy@yesbank", "Swiggy"),
    ("UPI-ZOMATO LTD-ZOMATO.ORDER@ICICI-ICIC0DC0099-412345678902-ORDER",
     "412345678902", "zomato.order@icici", "Zomato Ltd"),
    ("UPI/412345678903/Payment fro/uber.india@axisbank/AXIS BANK",
     "412345678903", "uber.india@axisbank", None),
    ("UPI/DR/412345678904/ZARA/HDFC/zara@hdfc/", "412345678904", "zara@hdfc", "Zara"),
])
def test_parse_upi_narration(narration, ref, vpa, name):
    assert parse_upi_narration(narration) == {"upi_ref": ref, "upi_vpa": vpa, "merchant_name": name}


def test_normalise_fi_account_keeps_only_upi():
    account = {
        "maskedAccNumber": "XXXXXXXX1234",
        "Transactions": {"Transaction": [
            {"type": "DEBIT", "mode": "UPI", "amount": "349.00",
             "transactionTimestamp": "2026-12-14T13:35:00+05:30",
             "narration": "UPI/DR/412345678901/SWIGGY/YESB/swiggy@yesbank/Payment"},
            {"type": "DEBIT", "mode": "ATM", "amount": "2000.00",
             "transactionTimestamp": "2026-12-14T10:00:00+05:30", "narration": "ATM WDL"},
            {"type": "CREDIT", "mode": "OTHERS", "amount": "500",
             "valueDate": "2026-12-13T00:00:00Z", "reference": "R1",
             "narration": "UPI/CR/no ref here/Friend"},
        ]},
    }
    rows = normalise_fi_account(account)
    assert len(rows) == 2
    assert rows[0].upi_ref == "412345678901" and rows[0].bank_account_last4 == "1234"
    assert rows[0].source == "AA" and rows[0].amount == Decimal("349.00")
    assert rows[1].type == "CREDIT" and rows[1].upi_ref == "R1"


def test_normalise_handles_missing_transactions():
    assert normalise_fi_account({"maskedAccNumber": "12"}) == []


def test_alert_and_bank_record_arriving_together_are_one_payment(sessions):
    """The alert has no reference, so the unique constraint cannot catch this one."""
    with sessions() as s:
        s.add(User(id=1, phone="+919123456789"))
        s.commit()
    rounds, errors = 5, []

    def report(gate, **fields):
        with sessions() as s:
            gate.wait(20)
            try:
                ingest_transaction(s, 1, tx(**fields))
            except Exception as exc:
                errors.append(exc)

    for n in range(rounds):
        gate = threading.Barrier(2)
        same = {"amount": f"{100 + n}"}
        threads = [threading.Thread(target=report, args=(gate,), kwargs={**same, "source": "NOTIFICATION", "upi_ref": None}),
                   threading.Thread(target=report, args=(gate,), kwargs={**same, "source": "AA", "upi_ref": f"{n:012d}"})]
        [t.start() for t in threads]
        [t.join() for t in threads]
    assert errors == []
    with sessions() as s:
        assert count(s) == rounds


# ------------------------------------------------- the phone sends again

ID, ID2 = "phone-made-id-0001", "phone-made-id-0002"


@pytest.mark.parametrize("source", ["NOTIFICATION", "MANUAL"])
def test_sending_again_after_a_lost_answer_changes_nothing(db, user, source):
    again = tx(upi_ref=None, source=source, client_id=ID)
    assert ingest_transaction(db, user.id, again)[0] == "created"
    for _ in range(3):
        assert ingest_transaction(db, user.id, again)[0] == "duplicate"
    assert count(db) == 1


def test_two_real_payments_have_two_ids(db, user):
    for client_id in (ID, ID2):
        assert ingest_transaction(db, user.id, tx(upi_ref=None, client_id=client_id))[0] == "created"
    assert count(db) == 2


def test_half_saved_batch_can_be_sent_again(db, user):
    batch = [tx(amount=f"{n}", client_id=f"{ID}-{n}") for n in (10, 20, 30)]
    ingest_batch(db, user.id, batch[:2])  # then the server stopped
    assert ingest_batch(db, user.id, batch) == {"created": 1, "merged": 0, "duplicate": 2}


def test_alert_that_joined_a_typed_in_payment_can_be_sent_again(db, user):
    ingest_transaction(db, user.id, tx(source="MANUAL", client_id=ID))
    alert = tx(client_id=ID2)
    assert ingest_transaction(db, user.id, alert)[0] == "merged"
    assert ingest_transaction(db, user.id, alert)[0] == "duplicate"
    assert count(db) == 1


def test_retry_brings_details_the_first_try_lacked(db, user):
    ingest_transaction(db, user.id, tx(client_id=ID))
    status, t = ingest_transaction(db, user.id, tx(client_id=ID, upi_ref="412345678901"))
    assert status == "merged" and t.upi_ref == "412345678901" and count(db) == 1


def test_retry_with_a_reference_that_is_already_stored_does_not_fail(db, user):
    ingest_transaction(db, user.id, tx(client_id=ID))
    ingest_transaction(db, user.id, tx(source="AA", upi_ref="412345678901", bank_account_last4="9999"))
    status, t = ingest_transaction(db, user.id, tx(client_id=ID, upi_ref="412345678901"))
    assert t.source == "AA" and status in ("merged", "duplicate")


def test_ids_belong_to_one_person(db, user):
    other = User(phone="+919000000000")
    db.add(other)
    db.commit()
    for who in (user, other):
        assert ingest_transaction(db, who.id, tx(client_id=ID))[0] == "created"


def test_simultaneous_retries_are_one_payment(sessions):
    with sessions() as s:
        s.add(User(id=1, phone="+919123456789"))
        s.commit()
    gate, results = threading.Barrier(5), []

    def send():
        with sessions() as s:
            gate.wait(20)
            try:
                results.append(ingest_transaction(s, 1, tx(client_id=ID))[0])
            except Exception as exc:
                results.append(exc)

    threads = [threading.Thread(target=send) for _ in range(5)]
    [t.start() for t in threads]
    [t.join() for t in threads]
    assert sorted(results, key=str) == ["created"] + ["duplicate"] * 4


@pytest.mark.parametrize("bad", ["short", "x" * 65, "has spaces in it 123", "a" * 15 + "\x00"])
def test_odd_ids_are_refused(bad):
    with pytest.raises(ValueError):
        tx(client_id=bad)
