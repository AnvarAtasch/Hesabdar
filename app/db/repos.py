"""Database access. All queries are scoped by shop_id so a second shop can never
see the first shop's customers or debts."""
from __future__ import annotations

from collections import defaultdict
from datetime import date

from sqlalchemy import exists, func, select, text
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import aliased

from app.config import Settings
from app.core.ledger import LedgerEntry
from app.db.tables import Customer, Entry, Shop, User


def to_ledger(rows: list[Entry]) -> list[LedgerEntry]:
    return [
        LedgerEntry(
            id=r.id,
            kind=r.kind,
            amount_qepik=r.amount_qepik,
            created_at=r.created_at,
            due_date=r.due_date,
            reverses_id=r.reverses_id,
        )
        for r in rows
    ]


# Advisory lock namespaces (pg_advisory_xact_lock(namespace, key)); held until commit.
_LOCK_BOOTSTRAP = 7201
_LOCK_SHOP_WRITES = 7202


async def lock_shop_writes(session: AsyncSession, shop_id: int) -> None:
    """Serialise every ledger write of one shop. A shop makes a few writes a minute, so
    this costs nothing, and it makes customer creation, duplicate-tap checks, undo and the
    balance printed on each receipt race-free. Take it FIRST in the transaction: entry ids
    are allocated after it, so for one shop the id order is the posting (commit) order."""
    await session.execute(
        text("SELECT pg_advisory_xact_lock(:ns, :key)"), {"ns": _LOCK_SHOP_WRITES, "key": shop_id}
    )


async def ensure_shop(session: AsyncSession, settings: Settings) -> int:
    """Single-shop bootstrap: create the shop and the owner users on first start.
    This bot serves exactly one shop; a database holding several is refused, never guessed."""
    await session.execute(text("SELECT pg_advisory_xact_lock(:ns, 0)"), {"ns": _LOCK_BOOTSTRAP})
    shops = list((await session.execute(select(Shop).order_by(Shop.id))).scalars())
    if len(shops) > 1:
        raise RuntimeError(
            f"database holds {len(shops)} shops; this bot serves exactly one. Refusing to start."
        )
    shop = shops[0] if shops else None
    if shop is not None:
        users = (
            await session.execute(
                select(User.tg_user_id, User.role).where(User.shop_id == shop.id)
            )
        ).all()
        owners = {tg for tg, role in users if role == "owner"}
        staff = {tg for tg, role in users if role != "owner"}
        if staff & settings.owner_ids:
            # OWNER_TG_IDS gets full access; a staff member there would be a silent promotion
            raise RuntimeError(
                "OWNER_TG_IDS lists a Telegram id that is staff (not owner) in this database. "
                "Refusing to start; remove it from OWNER_TG_IDS."
            )
        if users and not (owners & settings.owner_ids):
            # e.g. a restored database from another shop: never hand its ledger to new owners.
            # Only a real owner confirms the shop; a matching staff member does not.
            raise RuntimeError(
                "the shop in this database has users, but none of OWNER_TG_IDS is among its owners. "
                "Refusing to start."
            )
    if shop is None:
        shop = Shop(
            name=settings.shop_name,
            timezone=settings.timezone,
            default_due_days=settings.default_due_days,
        )
        session.add(shop)
        await session.flush()
    known = set(
        (await session.execute(select(User.tg_user_id).where(User.shop_id == shop.id))).scalars()
    )
    for tg_id in sorted(settings.owner_ids - known):
        session.add(User(shop_id=shop.id, tg_user_id=tg_id, role="owner"))
    await session.flush()
    return shop.id


async def user_id_for_tg(session: AsyncSession, shop_id: int, tg_user_id: int) -> int | None:
    return (
        await session.execute(
            select(User.id).where(User.shop_id == shop_id, User.tg_user_id == tg_user_id)
        )
    ).scalar_one_or_none()


async def list_customers(session: AsyncSession, shop_id: int) -> list[Customer]:
    return list(
        (
            await session.execute(
                select(Customer).where(Customer.shop_id == shop_id).order_by(Customer.name, Customer.id)
            )
        ).scalars()
    )


async def get_customer(session: AsyncSession, shop_id: int, customer_id: int) -> Customer | None:
    return (
        await session.execute(
            select(Customer).where(Customer.shop_id == shop_id, Customer.id == customer_id)
        )
    ).scalar_one_or_none()


async def add_customer(
    session: AsyncSession, shop_id: int, name: str, phone: str | None = None
) -> Customer:
    customer = Customer(shop_id=shop_id, name=name.strip(), phone=phone)
    session.add(customer)
    await session.flush()
    return customer


async def add_entry(
    session: AsyncSession,
    *,
    shop_id: int,
    customer_id: int,
    kind: str,
    amount_qepik: int,
    due_date: date | None = None,
    note: str | None = None,
    reverses_id: int | None = None,
    created_by: int | None = None,
    intent_id: str | None = None,
) -> Entry:
    entry = Entry(
        shop_id=shop_id,
        customer_id=customer_id,
        kind=kind,
        amount_qepik=amount_qepik,
        due_date=due_date,
        note=note or None,
        reverses_id=reverses_id,
        created_by=created_by,
        intent_id=intent_id,
    )
    session.add(entry)
    await session.flush()
    await session.refresh(entry)  # load server-side created_at
    return entry


async def entries_for_customer(session: AsyncSession, shop_id: int, customer_id: int) -> list[Entry]:
    return list(
        (
            await session.execute(
                select(Entry)
                .where(Entry.shop_id == shop_id, Entry.customer_id == customer_id)
                .order_by(Entry.id)  # posting order (see lock_shop_writes)
            )
        ).scalars()
    )


async def entries_by_customer(session: AsyncSession, shop_id: int) -> dict[int, list[Entry]]:
    rows = (
        await session.execute(
            select(Entry).where(Entry.shop_id == shop_id).order_by(Entry.id)
        )
    ).scalars()
    grouped: dict[int, list[Entry]] = defaultdict(list)
    for row in rows:
        grouped[row.customer_id].append(row)
    return grouped


async def last_live_entry(session: AsyncSession, shop_id: int) -> Entry | None:
    """The newest debt or payment of the shop that has not been reversed, searched over
    the whole ledger (not a window of recent rows)."""
    rev = aliased(Entry)
    return (
        await session.execute(
            select(Entry)
            .where(
                Entry.shop_id == shop_id,
                Entry.kind.in_(("debt", "payment")),
                ~exists().where(rev.reverses_id == Entry.id),
            )
            .order_by(Entry.id.desc())  # last POSTED, not last started
            .limit(1)
        )
    ).scalar_one_or_none()


async def is_reversed(session: AsyncSession, entry_id: int) -> bool:
    return bool(
        (await session.execute(select(func.count()).where(Entry.reverses_id == entry_id))).scalar_one()
    )


async def entry_by_intent(session: AsyncSession, shop_id: int, intent_id: str) -> Entry | None:
    return (
        await session.execute(
            select(Entry).where(Entry.shop_id == shop_id, Entry.intent_id == intent_id)
        )
    ).scalar_one_or_none()


async def get_entry(session: AsyncSession, shop_id: int, entry_id: int) -> Entry | None:
    return (
        await session.execute(select(Entry).where(Entry.shop_id == shop_id, Entry.id == entry_id))
    ).scalar_one_or_none()
