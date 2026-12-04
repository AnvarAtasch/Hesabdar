"""Money is stored as integer qepik (1 AZN = 100 qepik). Never floats, never Decimal
arithmetic that a precision setting could round."""
from __future__ import annotations

import re

# One entry may not exceed 1 000 000 000 AZN. Far above any real sale, far below the
# database's BIGINT limit (9.2e18), so a typo can never overflow a column or a total.
MAX_AMOUNT_QEPIK = 1_000_000_000 * 100

_AMOUNT = re.compile(r"(\d{1,10})(?:[.,](\d{1,2}))?")


def parse_azn(text: str) -> int:
    """'140' -> 14000, '12,5' -> 1250. Raises ValueError for zero, negative, junk,
    exponents, more than two decimals or more than MAX_AMOUNT_QEPIK."""
    m = _AMOUNT.fullmatch(text.strip())
    if m is None:
        raise ValueError(f"not an amount: {text!r}")
    whole, frac = m.group(1), m.group(2) or ""
    qepik = int(whole) * 100 + int(frac.ljust(2, "0") or 0)
    check_amount(qepik)
    return qepik


def check_amount(qepik: object) -> int:
    """The one rule for an amount anywhere in the system: a plain int in 1..MAX."""
    if type(qepik) is not int:  # bool, float, Decimal and str are all refused
        raise ValueError(f"amount must be integer qepik, got {type(qepik).__name__}")
    if not 0 < qepik <= MAX_AMOUNT_QEPIK:
        raise ValueError("amount out of range")
    return qepik


def format_azn(qepik: int) -> str:
    """14000 -> '140 ₼', 1250 -> '12.50 ₼', -500 -> '-5 ₼'."""
    sign = "-" if qepik < 0 else ""
    manat, kep = divmod(abs(qepik), 100)
    body = f"{manat}" if kep == 0 else f"{manat}.{kep:02d}"
    return f"{sign}{body} ₼"
