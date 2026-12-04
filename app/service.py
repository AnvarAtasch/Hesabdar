"""Use-cases that touch the database. Telegram handlers call these for every ledger read
and write, so a future web dashboard or WhatsApp channel reuses exactly the same rules.

Every write takes the shop's write lock first (repos.lock_shop_writes), so writes of one
shop happen one after another: no twin customers, no double booking, and the balance on
each receipt is the true balance right after that write."""
from __future__ import annotations

from collections.abc import Collection
from dataclasses import dataclass
from datetime import date, timedelta, tzinfo

from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.ledger import DEBT, PAYMENT, REVERSAL, CustomerStatus, compute_status
from app.core.matching import CustomerRef, Match, resolve
from app.core.money import check_amount
from app.core.parsing import MAX_NAME_LEN, MAX_NOTE_LEN
from app.db import repos
from app.db.tables import Customer, Entry


class AlreadyReversed(Exception):
    pass


class NeedsChoice(Exception):
    """A customer matching the new name appeared after the card was shown (for example
    another card for the same new person was confirmed first). The owner must choose
    again instead of the bot silently creating a second account."""

    def __init__(self, matches: tuple[Match, ...]) -> None:
        super().__init__("customer choice needed")
        self.matches = matches


@dataclass(frozen=True)
class SaveResult:
    customer: Customer
    status: CustomerStatus
    entry: Entry
    replayed: bool = False  # True: this card had already been saved; nothing new written


def customer_refs(customers) -> list[CustomerRef]:
    return [CustomerRef(c.id, c.name, tuple(c.aliases or ())) for c in customers]


async def _status(session, shop_id, customer_id, today, tz, stale_days, *, as_of_entry=None):
    """Customer position now, or right after entry `as_of_entry` was posted (ids are the
    posting order), which is what a replayed receipt must show."""
    rows = await repos.entries_for_customer(session, shop_id, customer_id)
    if as_of_entry is not None:
        rows = [r for r in rows if r.id <= as_of_entry]
    return compute_status(repos.to_ledger(rows), today, stale_days, tz)


async def customer_status(
    session: AsyncSession, shop_id: int, customer_id: int, *, today: date, tz: tzinfo, stale_days: int
) -> tuple[Customer, CustomerStatus, list[Entry]]:
    customer = await repos.get_customer(session, shop_id, customer_id)
    if customer is None:
        raise LookupError(f"customer {customer_id}")
    rows = await repos.entries_for_customer(session, shop_id, customer_id)
    return customer, compute_status(repos.to_ledger(rows), today, stale_days, tz), rows


async def save_entry(
    session: AsyncSession,
    *,
    shop_id: int,
    user_id: int | None,
    kind: str,
    amount_qepik: int,
    note: str,
    today: date,
    tz: tzinfo,
    stale_days: int,
    customer_id: int | None = None,
    new_customer_name: str | None = None,
    due_date: date | None = None,
    due_days: int | None = None,
    intent_id: str | None = None,
    seen_customer_ids: Collection[int] = (),
    actor_tg_id: int | None = None,
) -> SaveResult:
    """Append one debt or payment, creating the customer if asked. Call inside one
    transaction so a failure never leaves a half-saved customer.

    intent_id: the confirmation card's id. Saving the same card twice returns the first
    result (replayed=True) instead of writing again, even after a bot restart.
    due_date: the due date that was shown on the card (preferred over due_days).
    seen_customer_ids: customers the owner already saw and passed over when choosing to
    create a new one; any other matching customer raises NeedsChoice.
    actor_tg_id: the Telegram id of who confirmed; resolved to user_id after the lock."""
    check_amount(amount_qepik)
    if kind not in (DEBT, PAYMENT):
        raise ValueError(f"cannot save kind {kind!r}")
    if note and len(note) > MAX_NOTE_LEN:
        raise ValueError("note too long")
    if kind == DEBT:
        if due_date is None:
            if due_days is None:
                raise ValueError("a debt needs a due date")
            due_date = today + timedelta(days=due_days)
    else:
        due_date = None

    await repos.lock_shop_writes(session, shop_id)  # first statement: see lock_shop_writes
    if actor_tg_id is not None:
        user_id = await repos.user_id_for_tg(session, shop_id, actor_tg_id)

    if intent_id is not None:
        existing = await repos.entry_by_intent(session, shop_id, intent_id)
        if existing is not None:
            customer = await repos.get_customer(session, shop_id, existing.customer_id)
            assert customer is not None
            status = await _status(session, shop_id, customer.id, today, tz, stale_days,
                                   as_of_entry=existing.id)
            return SaveResult(customer, status, existing, replayed=True)

    if customer_id is None:
        name = (new_customer_name or "").strip()
        if not name:
            raise ValueError("customer_id or new_customer_name is required")
        if len(name) > MAX_NAME_LEN:
            raise ValueError("name too long")
        current = resolve(name, customer_refs(await repos.list_customers(session, shop_id)))
        if any(m.customer.id not in seen_customer_ids for m in current.matches):
            raise NeedsChoice(current.matches)
        customer = await repos.add_customer(session, shop_id, name)
    else:
        found = await repos.get_customer(session, shop_id, customer_id)
        if found is None:
            raise LookupError(f"customer {customer_id}")
        customer = found

    entry = await repos.add_entry(
        session,
        shop_id=shop_id,
        customer_id=customer.id,
        kind=kind,
        amount_qepik=amount_qepik,
        due_date=due_date,
        note=note,
        created_by=user_id,
        intent_id=intent_id,
    )
    status = await _status(session, shop_id, customer.id, today, tz, stale_days)
    return SaveResult(customer, status, entry)


async def find_saved(
    session: AsyncSession, shop_id: int, intent_id: str, *, today: date, tz: tzinfo, stale_days: int
) -> SaveResult | None:
    """The entry a confirmation card produced, if it was saved, with the position right
    after it was posted: a replayed receipt shows the original numbers, not today's."""
    entry = await repos.entry_by_intent(session, shop_id, intent_id)
    if entry is None:
        return None
    customer = await repos.get_customer(session, shop_id, entry.customer_id)
    assert customer is not None
    status = await _status(session, shop_id, customer.id, today, tz, stale_days,
                           as_of_entry=entry.id)
    return SaveResult(customer, status, entry, replayed=True)


async def last_undoable(session: AsyncSession, shop_id: int) -> tuple[Entry, Customer] | None:
    entry = await repos.last_live_entry(session, shop_id)
    if entry is None:
        return None
    customer = await repos.get_customer(session, shop_id, entry.customer_id)
    assert customer is not None
    return entry, customer


def _constraint_name(exc: IntegrityError) -> str | None:
    for candidate in (exc.orig, getattr(exc.orig, "__cause__", None)):
        name = getattr(candidate, "constraint_name", None)
        if name:
            return name
    return None


async def undo_entry(
    session: AsyncSession, *, shop_id: int, user_id: int | None, entry_id: int,
    actor_tg_id: int | None = None,
) -> tuple[Entry, Customer]:
    """Append a reversal for `entry_id`. The original row is never touched."""
    await repos.lock_shop_writes(session, shop_id)
    if actor_tg_id is not None:
        user_id = await repos.user_id_for_tg(session, shop_id, actor_tg_id)
    original = await repos.get_entry(session, shop_id, entry_id)
    if original is None or original.kind == REVERSAL:
        raise LookupError(f"entry {entry_id}")
    if await repos.is_reversed(session, original.id):
        raise AlreadyReversed(entry_id)
    customer = await repos.get_customer(session, shop_id, original.customer_id)
    assert customer is not None
    try:
        async with session.begin_nested():
            await repos.add_entry(
                session,
                shop_id=shop_id,
                customer_id=original.customer_id,
                kind=REVERSAL,
                amount_qepik=original.amount_qepik,
                reverses_id=original.id,
                note="ləğv",
                created_by=user_id,
            )
    except IntegrityError as exc:
        # Only the unique reversal target means "someone already undid it". Any other
        # integrity failure is a real error and must not be dressed up as success.
        if _constraint_name(exc) == "entries_reverses_id_key":
            raise AlreadyReversed(entry_id) from exc
        raise
    return original, customer


async def overview(
    session: AsyncSession, shop_id: int, *, today: date, tz: tzinfo, stale_days: int
) -> list[tuple[Customer, CustomerStatus]]:
    customers = {c.id: c for c in await repos.list_customers(session, shop_id)}
    grouped = await repos.entries_by_customer(session, shop_id)
    result: list[tuple[Customer, CustomerStatus]] = []
    for customer_id, rows in grouped.items():
        customer = customers.get(customer_id)
        if customer is not None:
            result.append((customer, compute_status(repos.to_ledger(rows), today, stale_days, tz)))
    return result


async def add_customer(session: AsyncSession, shop_id: int, name: str, phone: str | None) -> Customer:
    """/yeni: an explicit, deliberate new customer (namesakes allowed)."""
    if not name.strip() or len(name) > MAX_NAME_LEN:
        raise ValueError("bad name")
    await repos.lock_shop_writes(session, shop_id)
    return await repos.add_customer(session, shop_id, name, phone)
