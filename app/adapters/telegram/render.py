from __future__ import annotations

from datetime import date, datetime, tzinfo

from app import texts
from app.adapters.telegram.drafts import Draft
from app.adapters.telegram.keyboards import h
from app.core.ledger import DEBT, CustomerStatus, effective_entries
from app.core.money import format_azn
from app.db import repos
from app.db.tables import Customer, Entry


def fmt_date(value: date | datetime, tz: tzinfo) -> str:
    if isinstance(value, datetime):
        value = value.astimezone(tz).date()
    return value.strftime("%d.%m.%Y")


def kind_word(kind: str) -> str:
    return texts.KIND_DEBT if kind == DEBT else texts.KIND_PAYMENT


def render_card(draft: Draft) -> str:
    note = texts.CARD_NOTE.format(note=h(draft.note)) if draft.note else ""
    name = h(draft.customer_name or draft.new_customer_name or draft.query_name)
    if draft.kind == DEBT:
        return texts.CARD_DEBT.format(
            name=name,
            new=texts.CARD_NEW_FLAG if draft.new_customer_name else "",
            amount=format_azn(draft.amount_qepik),
            due=draft.due_date.strftime("%d.%m.%Y") if draft.due_date else "—",
            note=note,
        )
    return texts.CARD_PAYMENT.format(name=name, amount=format_azn(draft.amount_qepik), note=note)


def render_saved(kind: str, customer: Customer, status: CustomerStatus) -> str:
    """The receipt always describes the real balance: owes, clear, or credit left."""
    name = h(customer.name)
    if kind == DEBT:
        if status.balance_qepik > 0:
            return texts.SAVED_DEBT.format(name=name, balance=format_azn(status.balance_qepik))
        if status.balance_qepik == 0:
            return texts.SAVED_DEBT_CLEAR.format(name=name)
        return texts.SAVED_DEBT_CREDIT.format(name=name, credit=format_azn(-status.balance_qepik))
    if status.balance_qepik > 0:
        return texts.SAVED_PAYMENT_OWES.format(name=name, balance=format_azn(status.balance_qepik))
    if status.balance_qepik == 0:
        return texts.SAVED_PAYMENT_CLEAR.format(name=name)
    return texts.SAVED_PAYMENT_CREDIT.format(name=name, credit=format_azn(-status.balance_qepik))


def render_status(
    customer: Customer, status: CustomerStatus, rows: list[Entry], tz: tzinfo, recent: int = 8
) -> str:
    phone = f" · {h(customer.phone)}" if customer.phone else ""
    lines = [texts.STATUS_HEADER.format(name=h(customer.name), phone=phone)]
    if status.balance_qepik > 0:
        lines.append(texts.STATUS_OWES.format(balance=format_azn(status.balance_qepik)))
    elif status.balance_qepik == 0:
        lines.append(texts.STATUS_CLEAR)
    else:
        lines.append(texts.STATUS_CREDIT.format(credit=format_azn(-status.balance_qepik)))
    if status.is_overdue:
        lines.append(
            texts.STATUS_OVERDUE.format(
                amount=format_azn(status.overdue_qepik), days=status.days_overdue
            )
        )
    if status.is_stale and status.days_since_payment is not None:
        lines.append(texts.STATUS_STALE.format(days=status.days_since_payment))
    if status.last_payment_at is not None:
        lines.append(texts.STATUS_LAST_PAYMENT.format(date=fmt_date(status.last_payment_at, tz)))
    elif status.balance_qepik > 0:
        lines.append(texts.STATUS_NEVER_PAID)

    live_ids = {e.id for e in effective_entries(repos.to_ledger(rows))}
    live = [r for r in rows if r.id in live_ids][-recent:]
    if live:
        lines.append(texts.STATUS_RECENT)
        for r in live:
            lines.append(
                texts.STATUS_LINE.format(
                    date=fmt_date(r.created_at, tz),
                    kind=kind_word(r.kind),
                    amount=format_azn(r.amount_qepik),
                    note=f" — {h(r.note)}" if r.note else "",
                )
            )
    return "\n".join(lines)


def render_overdue(rows: list[tuple[Customer, CustomerStatus]]) -> str:
    overdue = sorted(
        (r for r in rows if r[1].is_overdue), key=lambda r: r[1].days_overdue, reverse=True
    )
    overdue_ids = {c.id for c, _ in overdue}
    stale = sorted(
        (r for r in rows if r[1].is_stale and r[0].id not in overdue_ids),
        key=lambda r: r[1].days_since_payment or 0,
        reverse=True,
    )
    if not overdue and not stale:
        return texts.OVERDUE_NONE
    blocks: list[str] = []
    if overdue:
        blocks.append(
            "\n".join(
                [texts.OVERDUE_TITLE.format(count=len(overdue))]
                + [
                    texts.OVERDUE_LINE.format(
                        name=h(c.name), amount=format_azn(s.overdue_qepik), days=s.days_overdue
                    )
                    for c, s in overdue
                ]
            )
        )
    if stale:
        blocks.append(
            "\n".join(
                [texts.STALE_TITLE.format(count=len(stale))]
                + [
                    texts.STALE_LINE.format(
                        name=h(c.name),
                        amount=format_azn(s.balance_qepik),
                        days=s.days_since_payment,
                    )
                    for c, s in stale
                ]
            )
        )
    return "\n\n".join(blocks)


def render_debtors(rows: list[tuple[Customer, CustomerStatus]]) -> str:
    debtors = sorted((r for r in rows if r[1].balance_qepik > 0), key=lambda r: -r[1].balance_qepik)
    if not debtors:
        return texts.LIST_NONE
    total = sum(s.balance_qepik for _, s in debtors)
    return "\n".join(
        [texts.LIST_TITLE.format(count=len(debtors), total=format_azn(total))]
        + [texts.LIST_LINE.format(name=h(c.name), amount=format_azn(s.balance_qepik)) for c, s in debtors]
    )


def render_undo_card(entry: Entry, customer: Customer, tz: tzinfo) -> str:
    return texts.UNDO_CARD.format(
        date=fmt_date(entry.created_at, tz),
        kind=kind_word(entry.kind),
        amount=format_azn(entry.amount_qepik),
        name=h(customer.name),
        note=f"\nQeyd: {h(entry.note)}" if entry.note else "",
    )


def chunk_lines(text: str, limit: int = 3500) -> list[str]:
    """Split a long message on line boundaries (Telegram caps messages at 4096 chars).
    A single line longer than the limit is cut into pieces as a last resort; input
    limits (name 100, note 300) keep real lines far below it."""
    chunks: list[str] = []
    current = ""
    lines: list[str] = []
    for line in text.split("\n"):
        while len(line) > limit:
            lines.append(line[:limit])
            line = line[limit:]
        lines.append(line)
    for line in lines:
        if current and len(current) + len(line) + 1 > limit:
            chunks.append(current)
            current = line
        else:
            current = f"{current}\n{line}" if current else line
    if current:
        chunks.append(current)
    return chunks
