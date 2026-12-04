"""Fuzzy customer-name matching that tolerates Azerbaijani / Russian spelling drift
(Fərid / Ferid / Farid / Фарид)."""
from __future__ import annotations

import re
from dataclasses import dataclass
from difflib import SequenceMatcher
from typing import Sequence

_TRANSLIT = str.maketrans(
    {
        # Azerbaijani / Turkish
        "ə": "e", "ı": "i", "ö": "o", "ü": "u", "ş": "s", "ç": "c", "ğ": "g",
        # Cyrillic (rough, for matching only)
        "а": "a", "б": "b", "в": "v", "г": "g", "д": "d", "е": "e", "ё": "e",
        "ж": "j", "з": "z", "и": "i", "й": "y", "к": "k", "л": "l", "м": "m",
        "н": "n", "о": "o", "п": "p", "р": "r", "с": "s", "т": "t", "у": "u",
        "ф": "f", "х": "x", "ц": "c", "ч": "c", "ш": "s", "щ": "s", "ы": "i",
        "э": "e", "ю": "u", "я": "a", "ә": "e", "ө": "o", "ү": "u", "һ": "h",
        "ғ": "g", "ҹ": "c", "ь": "", "ъ": "",
    }
)
_NON_WORD = re.compile(r"[^a-z0-9 ]+")

STRONG = 0.95


@dataclass(frozen=True)
class CustomerRef:
    id: int
    name: str
    aliases: tuple[str, ...] = ()


@dataclass(frozen=True)
class Match:
    customer: CustomerRef
    score: float


@dataclass(frozen=True)
class Resolution:
    kind: str  # "one" | "choose" | "none"
    matches: tuple[Match, ...]


def normalize(text: str) -> str:
    text = text.replace("İ", "i").replace("I", "i").lower().translate(_TRANSLIT)
    return " ".join(_NON_WORD.sub(" ", text).split())


def similarity(query: str, candidate: str) -> float:
    q, c = normalize(query), normalize(candidate)
    if not q or not c:
        return 0.0
    if q == c:
        return 1.0
    q_tokens, c_tokens = q.split(), c.split()
    if all(
        len(qt) >= 3 and any(ct.startswith(qt) for ct in c_tokens) for qt in q_tokens
    ):
        return STRONG
    return SequenceMatcher(None, q, c).ratio()


def find_candidates(
    query: str,
    customers: Sequence[CustomerRef],
    threshold: float = 0.72,
    limit: int = 5,
) -> list[Match]:
    scored: list[Match] = []
    for customer in customers:
        score = max(
            (similarity(query, n) for n in (customer.name, *customer.aliases)),
            default=0.0,
        )
        if score >= threshold:
            scored.append(Match(customer, score))
    scored.sort(key=lambda m: (-m.score, m.customer.name, m.customer.id))
    return scored[:limit]


def resolve(query: str, customers: Sequence[CustomerRef]) -> Resolution:
    """Pick the customer automatically only when exactly one is a strong match.
    A weak single match still goes to the user for confirmation: with money at
    stake, a wrong silent guess is worse than one extra tap."""
    matches = find_candidates(query, customers)
    if not matches:
        return Resolution("none", ())
    strong = [m for m in matches if m.score >= STRONG]
    if len(strong) == 1:
        return Resolution("one", (strong[0],))
    return Resolution("choose", tuple(matches))
