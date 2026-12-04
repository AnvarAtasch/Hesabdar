"""Pure ledger logic. No database, no Telegram, no clock: `today` is passed in.

Rules
- The ledger is append-only. A mistake is undone by a `reversal` entry that points
  at the original entry; both then drop out of every calculation.
- A payment settles the oldest debt first (by due date, then by creation time).
- A customer is overdue when a debt is still open after that allocation and its
  due date is before `today`.
- A customer is "stale" when they owe money and have not paid for `stale_days`
  (counted from their last payment, or from their first debt if they never paid),
  even if nothing is formally overdue.
"""
from __future__ import annotations

from dataclasses import dataclass
from datetime import date, datetime, timezone, tzinfo
from typing import Iterable

DEBT = "debt"
PAYMENT = "payment"
REVERSAL = "reversal"


@dataclass(frozen=True)
class LedgerEntry:
    id: int
    kind: str
    amount_qepik: int
    created_at: datetime
    due_date: date | None = None
    reverses_id: int | None = None


@dataclass(frozen=True)
class OpenDebt:
    entry_id: int
    remaining_qepik: int
    due_date: date


@dataclass(frozen=True)
class CustomerStatus:
    balance_qepik: int  # > 0: customer owes; < 0: customer has credit
    open_debts: tuple[OpenDebt, ...]
    overdue_qepik: int
    days_overdue: int  # 0 when nothing is overdue
    last_payment_at: datetime | None
    days_since_payment: int | None  # None when the customer owes nothing
    is_overdue: bool
    is_stale: bool


def effective_entries(entries: Iterable[LedgerEntry]) -> list[LedgerEntry]:
    """Debts and payments that have not been reversed."""
    items = list(entries)
    reversed_ids = {e.reverses_id for e in items if e.kind == REVERSAL}
    return [e for e in items if e.kind in (DEBT, PAYMENT) and e.id not in reversed_ids]


def last_effective_entry(entries: Iterable[LedgerEntry]) -> LedgerEntry | None:
    eff = effective_entries(entries)
    return max(eff, key=lambda e: e.id, default=None)


def compute_status(
    entries: Iterable[LedgerEntry],
    today: date,
    stale_days: int = 60,
    tz: tzinfo = timezone.utc,
) -> CustomerStatus:
    eff = effective_entries(entries)
    for e in eff:
        if e.amount_qepik <= 0:
            raise ValueError(f"entry {e.id}: amount must be positive")
        if e.kind == DEBT and e.due_date is None:
            raise ValueError(f"entry {e.id}: debt without due date")

    # Earliest due date first; equal due dates in posting order. Posting order is the id:
    # ids are allocated under the shop's write lock, so they follow commit order, whereas
    # timestamps can follow transaction-start order.
    debts = sorted(
        (e for e in eff if e.kind == DEBT),
        key=lambda e: (e.due_date, e.id),
    )
    payments = [e for e in eff if e.kind == PAYMENT]

    total_debt = sum(d.amount_qepik for d in debts)
    total_paid = sum(p.amount_qepik for p in payments)

    to_allocate = total_paid
    open_debts: list[OpenDebt] = []
    for d in debts:
        applied = min(d.amount_qepik, to_allocate)
        to_allocate -= applied
        remaining = d.amount_qepik - applied
        if remaining > 0:
            open_debts.append(OpenDebt(d.id, remaining, d.due_date))  # type: ignore[arg-type]

    balance = total_debt - total_paid
    overdue = [o for o in open_debts if o.due_date < today]
    overdue_qepik = sum(o.remaining_qepik for o in overdue)
    days_overdue = (today - min(o.due_date for o in overdue)).days if overdue else 0

    last_payment_at = max((p.created_at for p in payments), default=None)

    days_since_payment: int | None = None
    if balance > 0:
        reference = last_payment_at or min(d.created_at for d in debts)
        days_since_payment = (today - reference.astimezone(tz).date()).days

    return CustomerStatus(
        balance_qepik=balance,
        open_debts=tuple(open_debts),
        overdue_qepik=overdue_qepik,
        days_overdue=days_overdue,
        last_payment_at=last_payment_at,
        days_since_payment=days_since_payment,
        is_overdue=bool(overdue),
        is_stale=balance > 0
        and days_since_payment is not None
        and days_since_payment >= stale_days,
    )
