"""Fake Telegram transport + a driver for aiogram's real dispatcher.

Commands and button taps go in; the bot's outgoing calls are recorded in delivery order.
The fake can hold an outgoing edit back (to reorder deliveries), fail the next edit
(acknowledgement lost after commit), and every handler reads time from a settable clock."""
from __future__ import annotations

import asyncio
import random
import string
from datetime import datetime, timezone
from zoneinfo import ZoneInfo

from aiogram import Bot, Dispatcher
from aiogram.client.session.base import BaseSession
from aiogram.exceptions import TelegramNetworkError
from aiogram.methods import AnswerCallbackQuery, EditMessageText, SendMessage
from aiogram.types import Message, Update

from app.adapters.telegram.drafts import DraftStore
from app.adapters.telegram.handlers import build_router
from app.config import Settings

TZ = ZoneInfo("Asia/Baku")
STRANGER = 999


def rand_name() -> str:
    return "".join(random.choices(string.ascii_lowercase, k=9)).title()


class FakeTelegram(BaseSession):
    def __init__(self) -> None:
        super().__init__()
        self.calls: list = []
        self.hold_edits: list[asyncio.Event] = []
        self.fail_next_edit = False

    async def close(self) -> None: ...

    async def stream_content(self, *a, **k):  # pragma: no cover
        yield b""

    async def make_request(self, bot, method, timeout=None):
        if isinstance(method, EditMessageText):
            if self.hold_edits:
                gate = self.hold_edits.pop(0)
                await gate.wait()
            if self.fail_next_edit:
                self.fail_next_edit = False
                raise TelegramNetworkError(method=method, message="connection reset")
        self.calls.append(method)
        if isinstance(method, SendMessage):
            return Message.model_validate(
                {"message_id": len(self.calls), "date": datetime.now(),
                 "chat": {"id": method.chat_id, "type": "private"}, "text": method.text},
                context={"bot": bot},
            )
        return True

    def texts(self) -> list[str]:
        return [c.text for c in self.calls if isinstance(c, (SendMessage, EditMessageText))]

    def last_text(self) -> str:
        return self.texts()[-1]

    def alerts(self) -> list[str]:
        return [c.text for c in self.calls if isinstance(c, AnswerCallbackQuery) and c.text]

    def visible(self):
        """The message the owner is looking at: the last delivered send or edit."""
        return next(c for c in reversed(self.calls) if isinstance(c, (SendMessage, EditMessageText)))

    def last_buttons(self) -> list[str]:
        markup = next(c.reply_markup for c in reversed(self.calls) if getattr(c, "reply_markup", None))
        return [b.callback_data for row in markup.inline_keyboard for b in row]

    def visible_buttons(self) -> list[str]:
        markup = self.visible().reply_markup
        return [b.callback_data for row in markup.inline_keyboard for b in row] if markup else []

    def button(self, prefix: str, buttons: list[str] | None = None) -> str:
        return next(b for b in (buttons or self.last_buttons()) if b.startswith(prefix))


class Harness:
    def __init__(self, session_factory, shop_id: int, owners: list[int], settings: Settings) -> None:
        self.factory, self.shop_id, self.owners = session_factory, shop_id, owners
        self.owner = owners[0]
        self.settings = settings
        self.now = datetime(2026, 12, 2, 12, 0, tzinfo=timezone.utc)
        self._n = 0
        self.start()

    def start(self) -> None:
        """(Re)build bot and dispatcher. Calling it again simulates a restart: drafts are lost."""
        self.tg = FakeTelegram()
        self.bot = Bot("1:x", session=self.tg)
        self.dp = Dispatcher()
        self.dp.workflow_data.update(
            settings=self.settings, session_factory=self.factory, drafts=DraftStore(),
            shop_id=self.shop_id, tz=TZ, clock=lambda: self.now,
        )
        self.dp.include_router(build_router(self.settings))

    def _user(self, uid):
        return {"id": uid, "is_bot": False, "first_name": "T"}

    def _chat(self, uid, chat_type):
        if chat_type == "private":
            return {"id": uid, "type": "private"}
        return {"id": -100123, "type": chat_type, "title": "Dükan"}

    async def say(self, text: str, uid: int | None = None, chat_type: str = "private") -> None:
        uid = uid or self.owner
        self._n += 1
        entities = []
        if text.startswith("/"):
            entities = [{"type": "bot_command", "offset": 0, "length": len(text.split()[0])}]
        update = Update.model_validate(
            {"update_id": self._n, "message": {
                "message_id": self._n, "date": datetime.now(), "text": text, "entities": entities,
                "chat": self._chat(uid, chat_type), "from": self._user(uid)}},
            context={"bot": self.bot},
        )
        await self.dp.feed_update(self.bot, update)

    async def tap(self, data: str, uid: int | None = None, chat_type: str = "private") -> None:
        uid = uid or self.owner
        self._n += 1
        update = Update.model_validate(
            {"update_id": self._n, "callback_query": {
                "id": str(self._n), "chat_instance": "x", "data": data, "from": self._user(uid),
                "message": {"message_id": 1, "date": datetime.now(), "text": "card",
                            "chat": self._chat(uid, chat_type)}}},
            context={"bot": self.bot},
        )
        await self.dp.feed_update(self.bot, update)


async def make_harness(session_factory, n_owners: int = 1) -> Harness:
    from app.db.tables import Shop, User

    owners = [random.randint(10**8, 10**9) for _ in range(n_owners)]  # users are never deleted
    settings = Settings(bot_token="1:x", database_url="x", owner_tg_ids=",".join(map(str, owners)))
    async with session_factory() as s, s.begin():
        shop = Shop(name=f"shop-{rand_name()}")
        s.add(shop)
        await s.flush()
        for o in owners:
            s.add(User(shop_id=shop.id, tg_user_id=o, role="owner"))
        shop_id = shop.id
    return Harness(session_factory, shop_id, owners, settings)
