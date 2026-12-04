from __future__ import annotations

import logging
from dataclasses import replace
from datetime import date, timedelta, tzinfo

from aiogram import BaseMiddleware, F, Router
from aiogram.exceptions import TelegramAPIError, TelegramNetworkError
from aiogram.filters import Command, CommandObject
from aiogram.types import CallbackQuery, ErrorEvent, InlineKeyboardMarkup, Message

from app import service, texts
from app.adapters.telegram.drafts import DONE, OPEN, SAVING, Draft, DraftStore, Slot, UndoCard
from app.adapters.telegram.keyboards import choose_customer_kb, confirm_kb, h, undo_kb, who_kb
from app.adapters.telegram.render import (
    chunk_lines,
    kind_word,
    render_card,
    render_debtors,
    render_overdue,
    render_saved,
    render_status,
    render_undo_card,
)
from app.config import Settings
from app.core.ledger import DEBT, PAYMENT
from app.core.matching import Match, resolve
from app.core.money import format_azn
from app.core.parsing import MAX_NAME_LEN, ParseError, parse_money_command, parse_new_customer
from app.db import repos

log = logging.getLogger(__name__)


class OwnerOnly(BaseMiddleware):
    """Only the Telegram ids in OWNER_TG_IDS may use the bot, and only in a private chat
    with it. Ledger data (balances, phones, notes) is never sent into a group, even when
    an owner types a command there. Everyone else is refused before any handler runs."""

    def __init__(self, owner_ids: set[int]) -> None:
        self._owner_ids = owner_ids

    async def __call__(self, handler, event, data):
        chat = data.get("event_chat")
        if chat is None or chat.type != "private":
            if isinstance(event, CallbackQuery):  # the alert is seen by the tapper only
                await event.answer(texts.PRIVATE_ONLY, show_alert=True)
            return None  # in a group: stay silent
        user = data.get("event_from_user")
        if user is None or user.id not in self._owner_ids:
            if isinstance(event, Message):
                await event.answer(texts.NOT_OWNER)
            elif isinstance(event, CallbackQuery):
                await event.answer(texts.NOT_OWNER, show_alert=True)
            return None
        return await handler(event, data)


def _today(clock, tz: tzinfo) -> date:
    return clock().astimezone(tz).date()


async def _edit(cb: CallbackQuery, text: str, markup: InlineKeyboardMarkup | None = None) -> None:
    """Edit the card. A failed edit after a commit is logged, not raised: the row is saved,
    and the next tap on the same card shows the receipt again."""
    if not isinstance(cb.message, Message):
        return
    try:
        await cb.message.edit_text(text, reply_markup=markup)
    except TelegramNetworkError:
        log.warning("could not deliver a card edit; it will be shown again on the next tap")
    except TelegramAPIError as exc:
        if "message is not modified" not in str(exc):
            log.warning("card edit rejected: %s", exc)


async def _send_long(message: Message, text: str) -> None:
    for chunk in chunk_lines(text):
        await message.answer(chunk)


def build_router(settings: Settings) -> Router:
    router = Router(name="nisye")
    owner_only = OwnerOnly(settings.owner_ids)
    router.message.outer_middleware(owner_only)
    router.callback_query.outer_middleware(owner_only)

    def card_due(kind: str, today: date) -> date | None:
        return today + timedelta(days=settings.default_due_days) if kind == DEBT else None

    async def my_slot(cb: CallbackQuery, slot: Slot | None, kind: type) -> bool:
        if slot is None or not isinstance(slot.item, kind):
            await cb.answer(texts.EXPIRED, show_alert=True)
            return False
        if slot.item.tg_user_id != cb.from_user.id:
            await cb.answer(texts.NOT_YOURS, show_alert=True)
            return False
        return True

    def chooser(drafts: DraftStore, draft: Draft, matches: tuple[Match, ...], allow_new: bool):
        """A fresh chooser card. It remembers which customers it showed, so choosing
        'new customer' later is a deliberate decision about exactly those people."""
        base = replace(
            draft, customer_id=None, customer_name=None, new_customer_name=None,
            seen_customer_ids=frozenset(m.customer.id for m in matches),
        )
        token = drafts.put(base)
        return choose_customer_kb(token, matches, draft.query_name if allow_new else None)

    # ---- starting a sale or payment ------------------------------------------------

    async def begin_money(
        message: Message, args: str | None, kind: str, *, session_factory, drafts: DraftStore,
        shop_id: int, tz: tzinfo, clock,
    ) -> None:
        usage = texts.USAGE_DEBT if kind == DEBT else texts.USAGE_PAYMENT
        try:
            parsed = parse_money_command(args or "")
        except ParseError as exc:
            reply = {"bad_amount": texts.BAD_AMOUNT, "too_long": texts.TOO_LONG}.get(exc.code, usage)
            await message.answer(reply)
            return

        async with session_factory() as session:
            customers = await repos.list_customers(session, shop_id)
        resolution = resolve(parsed.name, service.customer_refs(customers))

        draft = Draft(
            kind=kind,
            amount_qepik=parsed.amount_qepik,
            note=parsed.note,
            query_name=parsed.name,
            tg_user_id=message.from_user.id,
            due_date=card_due(kind, _today(clock, tz)),
        )
        if resolution.kind == "choose":
            await message.answer(
                texts.CHOOSE.format(name=h(parsed.name)),
                reply_markup=chooser(drafts, draft, resolution.matches, kind == DEBT),
            )
            return
        if resolution.kind == "one":
            customer = resolution.matches[0].customer
            draft = replace(draft, customer_id=customer.id, customer_name=customer.name)
        elif kind != DEBT:
            await message.answer(texts.NOT_FOUND.format(name=h(parsed.name)))
            return
        else:
            draft = replace(draft, new_customer_name=parsed.name)

        token = drafts.put(draft)
        await message.answer(render_card(draft), reply_markup=confirm_kb(token))

    async def show_customer(
        target: Message, customer_id: int, *, session_factory, shop_id: int, tz: tzinfo, clock
    ) -> None:
        async with session_factory() as session:
            customer, status, rows = await service.customer_status(
                session, shop_id, customer_id, today=_today(clock, tz), tz=tz,
                stale_days=settings.stale_days,
            )
        await _send_long(target, render_status(customer, status, rows, tz))

    # ---- commands --------------------------------------------------------------------

    @router.message(Command("start", "help"))
    async def cmd_start(message: Message) -> None:
        await message.answer(texts.HELP)

    @router.message(Command("borc"))
    async def cmd_debt(message: Message, command: CommandObject, session_factory, drafts,
                       shop_id, tz, clock) -> None:
        await begin_money(message, command.args, DEBT, session_factory=session_factory,
                          drafts=drafts, shop_id=shop_id, tz=tz, clock=clock)

    @router.message(Command("odenis"))
    async def cmd_payment(message: Message, command: CommandObject, session_factory, drafts,
                          shop_id, tz, clock) -> None:
        await begin_money(message, command.args, PAYMENT, session_factory=session_factory,
                          drafts=drafts, shop_id=shop_id, tz=tz, clock=clock)

    @router.message(Command("yeni"))
    async def cmd_new(message: Message, command: CommandObject, session_factory, shop_id) -> None:
        try:
            parsed = parse_new_customer(command.args or "")
        except ParseError as exc:
            await message.answer(texts.TOO_LONG if exc.code == "too_long" else texts.USAGE_NEW)
            return
        async with session_factory() as session, session.begin():
            customer = await service.add_customer(session, shop_id, parsed.name, parsed.phone)
        await message.answer(texts.CUSTOMER_CREATED.format(name=h(customer.name)))

    @router.message(Command("kim"))
    async def cmd_who(message: Message, command: CommandObject, session_factory, shop_id, tz,
                      clock) -> None:
        query = (command.args or "").strip()
        if not query:
            await message.answer(texts.USAGE_WHO)
            return
        if len(query) > MAX_NAME_LEN:  # never echo an arbitrarily long query back
            await message.answer(texts.TOO_LONG)
            return
        async with session_factory() as session:
            customers = await repos.list_customers(session, shop_id)
        resolution = resolve(query, service.customer_refs(customers))
        if resolution.kind == "none":
            await message.answer(texts.NOT_FOUND.format(name=h(query)))
        elif resolution.kind == "one":
            await show_customer(message, resolution.matches[0].customer.id,
                                session_factory=session_factory, shop_id=shop_id, tz=tz, clock=clock)
        else:
            await message.answer(texts.CHOOSE.format(name=h(query)),
                                 reply_markup=who_kb(resolution.matches))

    @router.message(Command("gecikmis"))
    async def cmd_overdue(message: Message, session_factory, shop_id, tz, clock) -> None:
        async with session_factory() as session:
            rows = await service.overview(session, shop_id, today=_today(clock, tz), tz=tz,
                                          stale_days=settings.stale_days)
        await _send_long(message, render_overdue(rows))

    @router.message(Command("siyahi"))
    async def cmd_list(message: Message, session_factory, shop_id, tz, clock) -> None:
        async with session_factory() as session:
            rows = await service.overview(session, shop_id, today=_today(clock, tz), tz=tz,
                                          stale_days=settings.stale_days)
        await _send_long(message, render_debtors(rows))

    @router.message(Command("sil"))
    async def cmd_undo(message: Message, session_factory, drafts, shop_id, tz) -> None:
        async with session_factory() as session:
            last = await service.last_undoable(session, shop_id)
        if last is None:
            await message.answer(texts.UNDO_NONE)
            return
        entry, customer = last
        token = drafts.put(UndoCard(entry_id=entry.id, tg_user_id=message.from_user.id))
        await message.answer(render_undo_card(entry, customer, tz), reply_markup=undo_kb(token))

    # ---- choosing a customer -----------------------------------------------------------

    @router.callback_query(F.data.startswith("pick:"))
    async def cb_pick(cb: CallbackQuery, session_factory, drafts, shop_id) -> None:
        _, token, customer_id = cb.data.split(":")
        slot = drafts.get(token)
        if not await my_slot(cb, slot, Draft):
            return
        # The chooser is single-use and is consumed before anything else can run, so a
        # second, late pick can never rewrite a card that already shows another person.
        drafts.take(token)
        async with session_factory() as session:
            customer = await repos.get_customer(session, shop_id, int(customer_id))
        if customer is None:
            await cb.answer(texts.EXPIRED, show_alert=True)
            return
        draft = replace(slot.item, customer_id=customer.id, customer_name=customer.name,
                        new_customer_name=None)
        await _edit(cb, render_card(draft), confirm_kb(drafts.put(draft)))
        await cb.answer()

    @router.callback_query(F.data.startswith("new:"))
    async def cb_new(cb: CallbackQuery, drafts) -> None:
        token = cb.data.split(":", 1)[1]
        slot = drafts.get(token)
        if not await my_slot(cb, slot, Draft) or slot.item.kind != DEBT:
            return
        drafts.take(token)
        draft = replace(slot.item, customer_id=None, customer_name=None,
                        new_customer_name=slot.item.query_name)
        await _edit(cb, render_card(draft), confirm_kb(drafts.put(draft)))
        await cb.answer()

    # ---- confirming ----------------------------------------------------------------------

    @router.callback_query(F.data.startswith("ok:"))
    async def cb_save(cb: CallbackQuery, session_factory, drafts, shop_id, tz, clock) -> None:
        token = cb.data.split(":", 1)[1]
        today = _today(clock, tz)
        slot = drafts.get(token)
        if slot is None:
            # Saved before a restart (or by a tap whose receipt got lost)? Show that receipt.
            async with session_factory() as session:
                saved = await service.find_saved(session, shop_id, token, today=today, tz=tz,
                                                 stale_days=settings.stale_days)
            if saved is None:
                await cb.answer(texts.EXPIRED, show_alert=True)
                return
            await _edit(cb, render_saved(saved.entry.kind, saved.customer, saved.status))
            await cb.answer()
            return
        if not await my_slot(cb, slot, Draft):
            return
        if slot.state == DONE:
            await _edit(cb, slot.receipt or texts.ALREADY_SAVED)
            await cb.answer()
            return
        if slot.state == SAVING:
            await cb.answer(texts.SAVING_NOW)
            return

        slot.state = SAVING
        draft: Draft = slot.item
        try:
            async with session_factory() as session, session.begin():
                result = await service.save_entry(
                    session,
                    shop_id=shop_id,
                    user_id=None,
                    actor_tg_id=cb.from_user.id,  # looked up after the shop lock
                    kind=draft.kind,
                    amount_qepik=draft.amount_qepik,
                    note=draft.note,
                    customer_id=draft.customer_id,
                    new_customer_name=draft.new_customer_name,
                    due_date=draft.due_date,
                    intent_id=token,
                    seen_customer_ids=draft.seen_customer_ids,
                    today=today,
                    tz=tz,
                    stale_days=settings.stale_days,
                )
        except service.NeedsChoice as need:
            drafts.take(token)
            await _edit(
                cb,
                texts.CHOOSE_AGAIN.format(name=h(draft.query_name)),
                chooser(drafts, draft, need.matches, allow_new=True),
            )
            await cb.answer()
            return
        except Exception:
            slot.state = OPEN  # nothing was written: the same card can be tapped again
            log.exception("saving entry failed")
            await cb.answer(texts.ERROR, show_alert=True)
            return

        slot.state, slot.receipt = DONE, render_saved(draft.kind, result.customer, result.status)
        await _edit(cb, slot.receipt)
        await cb.answer()

    @router.callback_query(F.data.startswith("no:"))
    async def cb_cancel(cb: CallbackQuery, session_factory, drafts, shop_id, tz, clock) -> None:
        token = cb.data.split(":", 1)[1]
        slot = drafts.get(token)
        if slot is None:
            async with session_factory() as session:
                saved = await service.find_saved(session, shop_id, token, today=_today(clock, tz),
                                                 tz=tz, stale_days=settings.stale_days)
            if saved is not None:  # it was saved: never relabel a saved card "cancelled"
                await cb.answer(texts.ALREADY_SAVED, show_alert=True)
                await _edit(cb, render_saved(saved.entry.kind, saved.customer, saved.status))
                return
            await _edit(cb, texts.CANCELLED)
            await cb.answer()
            return
        if not await my_slot(cb, slot, Draft):
            return
        if slot.state == DONE:
            await cb.answer(texts.ALREADY_SAVED, show_alert=True)
            await _edit(cb, slot.receipt or texts.ALREADY_SAVED)
            return
        if slot.state == SAVING:
            await cb.answer(texts.SAVING_NOW, show_alert=True)
            return
        drafts.take(token)
        await _edit(cb, texts.CANCELLED)
        await cb.answer()

    # ---- looking up and undoing ------------------------------------------------------------

    @router.callback_query(F.data.startswith("who:"))
    async def cb_who(cb: CallbackQuery, session_factory, shop_id, tz, clock) -> None:
        if isinstance(cb.message, Message):
            try:
                await show_customer(cb.message, int(cb.data.split(":", 1)[1]),
                                    session_factory=session_factory, shop_id=shop_id, tz=tz,
                                    clock=clock)
            except LookupError:
                await cb.answer(texts.EXPIRED, show_alert=True)
                return
        await cb.answer()

    @router.callback_query(F.data.startswith("undo:"))
    async def cb_undo(cb: CallbackQuery, session_factory, drafts, shop_id) -> None:
        token = cb.data.split(":", 1)[1]
        slot = drafts.get(token)
        if not await my_slot(cb, slot, UndoCard):
            return
        if slot.state == DONE:
            await _edit(cb, slot.receipt or texts.UNDO_ALREADY)
            await cb.answer()
            return
        if slot.state == SAVING:
            await cb.answer(texts.SAVING_NOW)
            return
        slot.state = SAVING
        try:
            async with session_factory() as session, session.begin():
                original, customer = await service.undo_entry(
                    session, shop_id=shop_id, user_id=None, actor_tg_id=cb.from_user.id,
                    entry_id=slot.item.entry_id,
                )
        except service.AlreadyReversed:
            slot.state, slot.receipt = DONE, texts.UNDO_ALREADY
            await _edit(cb, slot.receipt)
            await cb.answer()
            return
        except LookupError:
            drafts.take(token)
            await cb.answer(texts.EXPIRED, show_alert=True)
            return
        except Exception:
            slot.state = OPEN
            log.exception("undo failed")
            await cb.answer(texts.ERROR, show_alert=True)
            return
        slot.state = DONE
        slot.receipt = texts.UNDONE.format(
            kind=kind_word(original.kind), amount=format_azn(original.amount_qepik),
            name=h(customer.name),
        )
        await _edit(cb, slot.receipt)
        await cb.answer()

    @router.callback_query(F.data.startswith("keep:"))
    async def cb_keep(cb: CallbackQuery, drafts) -> None:
        token = cb.data.split(":", 1)[1]
        slot = drafts.get(token)
        if not await my_slot(cb, slot, UndoCard):
            return
        if slot.state != OPEN:
            await cb.answer(texts.SAVING_NOW if slot.state == SAVING else texts.UNDO_ALREADY)
            return
        drafts.take(token)  # the card is finished: a late "undo" tap finds nothing
        await _edit(cb, texts.KEPT)
        await cb.answer()

    @router.error()
    async def on_error(event: ErrorEvent) -> None:
        log.error("unhandled error in update", exc_info=event.exception)

    return router
