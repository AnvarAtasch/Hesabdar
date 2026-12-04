"""Pending confirmation cards (sales, payments, undo) waiting for the owner's tap.

Each card is an immutable snapshot: exactly what the card shows (customer, amount, kind,
note, due date) and nothing else. Changing anything, such as picking a customer, makes a
NEW snapshot with a NEW token, so a button can only ever book the terms printed next to it.

The token doubles as the intent id stored with the ledger row (entries.intent_id). That
row, not this in-memory store, is the proof a card was saved: after a restart a tap on an
old "Yaz" button finds the row and shows its receipt instead of booking again."""
from __future__ import annotations

import secrets
import time
from dataclasses import dataclass, field
from datetime import date

DRAFT_TTL_SECONDS = 15 * 60

OPEN, SAVING, DONE = "open", "saving", "done"


@dataclass(frozen=True)
class Draft:
    kind: str  # "debt" | "payment"
    amount_qepik: int
    note: str
    query_name: str
    tg_user_id: int
    customer_id: int | None = None
    customer_name: str | None = None
    new_customer_name: str | None = None  # set when the customer should be created on save
    due_date: date | None = None  # computed once, when the card is shown
    # customers the owner was shown (and passed over) before choosing "new customer"
    seen_customer_ids: frozenset[int] = field(default_factory=frozenset)


@dataclass(frozen=True)
class UndoCard:
    entry_id: int
    tg_user_id: int


@dataclass
class Slot:
    item: Draft | UndoCard
    created_at: float
    state: str = OPEN
    receipt: str | None = None  # what the card was turned into once DONE


class DraftStore:
    def __init__(self, ttl: float = DRAFT_TTL_SECONDS, clock=time.monotonic) -> None:
        self._items: dict[str, Slot] = {}
        self._ttl = ttl
        self._clock = clock

    def put(self, item: Draft | UndoCard) -> str:
        self._purge()
        token = secrets.token_urlsafe(9)  # 12 chars; fits Telegram's 64-byte callback data
        self._items[token] = Slot(item, self._clock())
        return token

    def get(self, token: str) -> Slot | None:
        self._purge()
        return self._items.get(token)

    def take(self, token: str) -> Slot | None:
        self._purge()
        return self._items.pop(token, None)

    def _purge(self) -> None:
        now = self._clock()
        for token in [t for t, s in self._items.items() if now - s.created_at > self._ttl]:
            del self._items[token]
