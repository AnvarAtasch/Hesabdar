from __future__ import annotations

from html import escape

from aiogram.types import InlineKeyboardMarkup
from aiogram.utils.keyboard import InlineKeyboardBuilder

from app import texts
from app.core.matching import Match


def confirm_kb(token: str) -> InlineKeyboardMarkup:
    kb = InlineKeyboardBuilder()
    kb.button(text=texts.BTN_SAVE, callback_data=f"ok:{token}")
    kb.button(text=texts.BTN_CANCEL, callback_data=f"no:{token}")
    kb.adjust(2)
    return kb.as_markup()


def choose_customer_kb(
    token: str, matches: tuple[Match, ...], new_name: str | None
) -> InlineKeyboardMarkup:
    kb = InlineKeyboardBuilder()
    for m in matches:
        kb.button(text=m.customer.name, callback_data=f"pick:{token}:{m.customer.id}")
    if new_name:
        kb.button(text=texts.BTN_NEW_CUSTOMER.format(name=new_name), callback_data=f"new:{token}")
    kb.button(text=texts.BTN_CANCEL, callback_data=f"no:{token}")
    kb.adjust(1)
    return kb.as_markup()


def who_kb(matches: tuple[Match, ...]) -> InlineKeyboardMarkup:
    kb = InlineKeyboardBuilder()
    for m in matches:
        kb.button(text=m.customer.name, callback_data=f"who:{m.customer.id}")
    kb.adjust(1)
    return kb.as_markup()


def undo_kb(token: str) -> InlineKeyboardMarkup:
    kb = InlineKeyboardBuilder()
    kb.button(text=texts.BTN_UNDO, callback_data=f"undo:{token}")
    kb.button(text=texts.BTN_KEEP, callback_data=f"keep:{token}")
    kb.adjust(2)
    return kb.as_markup()


def h(value: str | None) -> str:
    """HTML-escape user-supplied text before it goes into a message."""
    return escape(value or "", quote=False)
