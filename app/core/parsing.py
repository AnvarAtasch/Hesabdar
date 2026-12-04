"""Parsing of the text commands.

/borc  <name...> <amount> [currency] [note...]
/odenis <name...> <amount> [currency] [note...]
/yeni  <name...> [phone]

The amount is the first token that is a plain number, so sizes like '2XL' never
get mistaken for money. Everything before it is the name, everything after is the note.
"""
from __future__ import annotations

import re
from dataclasses import dataclass

from app.core.money import parse_azn

_AMOUNT_TOKEN = re.compile(r"(\d+(?:[.,]\d{1,2})?)(?:₼|azn|manat|man)?", re.IGNORECASE)
# Looks like a number but is not a valid amount, e.g. '12.345' or '1.000,50'. Such a token
# before the amount is a typo, not part of the customer's name.
_NUMBERISH = re.compile(r"[\d.,]*\d[\d.,]*(?:₼|azn|manat|man)?", re.IGNORECASE)
_CURRENCY_WORDS = {"azn", "manat", "man", "₼"}  # not "m": that is a clothing size
_PHONE_TOKEN = re.compile(r"\+?[\d\-()]{7,}")

MAX_NAME_LEN = 100
MAX_NOTE_LEN = 300  # keeps every card and status message well inside Telegram's 4096 chars


class ParseError(ValueError):
    def __init__(self, code: str) -> None:
        super().__init__(code)
        self.code = code  # "empty" | "no_name" | "no_amount" | "bad_amount" | "too_long"


@dataclass(frozen=True)
class MoneyCommand:
    name: str
    amount_qepik: int
    note: str


@dataclass(frozen=True)
class NewCustomerCommand:
    name: str
    phone: str | None


def parse_money_command(args: str) -> MoneyCommand:
    tokens = args.split()
    if not tokens:
        raise ParseError("empty")
    idx = next((i for i, t in enumerate(tokens) if _AMOUNT_TOKEN.fullmatch(t)), None)
    before = tokens if idx is None else tokens[:idx]
    if any(_NUMBERISH.fullmatch(t) for t in before):
        raise ParseError("bad_amount")
    if idx is None:
        raise ParseError("no_amount")
    if idx == 0:
        raise ParseError("no_name")
    match = _AMOUNT_TOKEN.fullmatch(tokens[idx])
    assert match is not None
    try:
        amount = parse_azn(match.group(1))
    except ValueError as exc:
        raise ParseError("bad_amount") from exc
    rest = tokens[idx + 1 :]
    if rest and rest[0].casefold() in _CURRENCY_WORDS:
        rest = rest[1:]
    name, note = " ".join(tokens[:idx]), " ".join(rest)
    if len(name) > MAX_NAME_LEN or len(note) > MAX_NOTE_LEN:
        raise ParseError("too_long")
    return MoneyCommand(name, amount, note)


def parse_new_customer(args: str) -> NewCustomerCommand:
    tokens = args.split()
    if not tokens:
        raise ParseError("empty")
    phone = None
    if len(tokens) > 1 and _PHONE_TOKEN.fullmatch(tokens[-1]):
        phone = tokens[-1]
        tokens = tokens[:-1]
    name = " ".join(tokens)
    if not name:
        raise ParseError("no_name")
    if len(name) > MAX_NAME_LEN:
        raise ParseError("too_long")
    return NewCustomerCommand(name, phone)
