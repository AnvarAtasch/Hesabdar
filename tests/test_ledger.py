from datetime import date, datetime, timedelta, timezone

import pytest

from app.core.ledger import (
    DEBT,
    PAYMENT,
    REVERSAL,
    LedgerEntry,
    compute_status,
    effective_entries,
    last_effective_entry,
)

UTC = timezone.utc
T0 = datetime(2026, 9, 1, 10, 0, tzinfo=UTC)
TODAY = date(2026, 11, 29)


def debt(id, amount, due, at=T0):
    return LedgerEntry(id, DEBT, amount, at, due_date=due)


def pay(id, amount, at=T0):
    return LedgerEntry(id, PAYMENT, amount, at)


def rev(id, target, at=T0):
    return LedgerEntry(id, REVERSAL, 1, at, reverses_id=target)


def test_empty_ledger():
    s = compute_status([], TODAY)
    assert s.balance_qepik == 0 and not s.is_overdue and not s.is_stale
    assert s.days_since_payment is None


def test_simple_debt_not_yet_due():
    s = compute_status([debt(1, 14000, date(2026, 12, 15))], TODAY)
    assert s.balance_qepik == 14000
    assert not s.is_overdue and s.days_overdue == 0


def test_due_today_is_not_overdue():
    assert not compute_status([debt(1, 100, TODAY)], TODAY).is_overdue


def test_overdue_days_count_from_oldest_open_due_date():
    s = compute_status([debt(1, 100, date(2026, 11, 19))], TODAY)
    assert s.is_overdue and s.days_overdue == 10 and s.overdue_qepik == 100


def test_payment_settles_oldest_debt_first():
    entries = [
        debt(1, 10000, date(2026, 10, 1), T0),
        debt(2, 5000, date(2026, 12, 20), T0 + timedelta(days=1)),
        pay(3, 10000, T0 + timedelta(days=2)),
    ]
    s = compute_status(entries, TODAY)
    assert s.balance_qepik == 5000
    assert [o.entry_id for o in s.open_debts] == [2]
    assert not s.is_overdue  # the overdue debt was fully paid


def test_partial_payment_leaves_remainder_overdue():
    entries = [debt(1, 10000, date(2026, 10, 1)), pay(2, 4000, T0 + timedelta(days=1))]
    s = compute_status(entries, TODAY)
    assert s.balance_qepik == 6000 and s.overdue_qepik == 6000
    assert s.days_overdue == (TODAY - date(2026, 10, 1)).days


def test_overpayment_becomes_credit():
    s = compute_status([debt(1, 1000, date(2026, 10, 1)), pay(2, 1500)], TODAY)
    assert s.balance_qepik == -500 and not s.is_overdue and s.days_since_payment is None


def test_reversal_cancels_both_entries():
    entries = [debt(1, 14000, date(2026, 10, 1)), rev(2, 1)]
    assert effective_entries(entries) == []
    assert compute_status(entries, TODAY).balance_qepik == 0


def test_reversed_payment_restores_the_debt():
    entries = [debt(1, 1000, date(2026, 10, 1)), pay(2, 1000), rev(3, 2)]
    assert compute_status(entries, TODAY).balance_qepik == 1000


def test_stale_when_never_paid_for_60_days():
    s = compute_status([debt(1, 100, date(2026, 12, 30), T0)], TODAY, stale_days=60)
    assert s.is_stale and not s.is_overdue  # nothing due yet, but 89 days without a payment


def test_not_stale_after_a_recent_payment():
    last = datetime(2026, 11, 20, tzinfo=UTC)
    s = compute_status([debt(1, 5000, date(2026, 12, 30), T0), pay(2, 100, last)], TODAY)
    assert s.days_since_payment == 9 and not s.is_stale


def test_stale_boundary_is_inclusive():
    start = datetime(2026, 9, 30, 12, tzinfo=UTC)  # exactly 60 days before TODAY
    s = compute_status([debt(1, 100, date(2026, 12, 30), start)], TODAY, stale_days=60)
    assert s.days_since_payment == 60 and s.is_stale


def test_no_stale_flag_for_paid_up_customers():
    s = compute_status([debt(1, 100, date(2026, 10, 1)), pay(2, 100)], TODAY)
    assert not s.is_stale


def test_last_effective_entry_skips_reversed():
    entries = [
        debt(1, 100, date(2026, 10, 1), T0),
        debt(2, 200, date(2026, 10, 2), T0 + timedelta(hours=1)),
        rev(3, 2, T0 + timedelta(hours=2)),
    ]
    assert last_effective_entry(entries).id == 1


def test_debt_without_due_date_is_rejected():
    with pytest.raises(ValueError):
        compute_status([LedgerEntry(1, DEBT, 100, T0)], TODAY)
