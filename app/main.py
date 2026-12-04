from __future__ import annotations

import asyncio
import logging
from datetime import datetime, timezone
from zoneinfo import ZoneInfo

from aiogram import Bot, Dispatcher
from aiogram.client.default import DefaultBotProperties
from aiogram.enums import ParseMode
from aiogram.types import BotCommand

from app.adapters.telegram.drafts import DraftStore
from app.adapters.telegram.handlers import build_router
from app.config import Settings
from app.db import repos
from app.db.session import make_session_factory

COMMANDS = [
    BotCommand(command="borc", description="Borc yaz: Ad məbləğ [qeyd]"),
    BotCommand(command="odenis", description="Ödəniş yaz: Ad məbləğ"),
    BotCommand(command="kim", description="Müştərinin borcu"),
    BotCommand(command="gecikmis", description="Gecikmiş borclar"),
    BotCommand(command="siyahi", description="Bütün borclular"),
    BotCommand(command="yeni", description="Yeni müştəri"),
    BotCommand(command="sil", description="Sonuncu qeydi ləğv et"),
]


async def main() -> None:
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s")
    settings = Settings()
    if not settings.owner_ids:
        raise SystemExit("OWNER_TG_IDS is empty: nobody would be allowed to use the bot.")

    engine, session_factory = make_session_factory(settings.database_url)
    try:
        async with session_factory() as session, session.begin():
            shop_id = await repos.ensure_shop(session, settings)
    except RuntimeError as exc:  # e.g. a restored database that holds several shops
        await engine.dispose()
        raise SystemExit(str(exc)) from exc

    bot = Bot(token=settings.bot_token, default=DefaultBotProperties(parse_mode=ParseMode.HTML))
    dp = Dispatcher()
    dp.workflow_data.update(
        settings=settings,
        session_factory=session_factory,
        drafts=DraftStore(),
        shop_id=shop_id,
        tz=ZoneInfo(settings.timezone),
        clock=lambda: datetime.now(timezone.utc),
    )
    dp.include_router(build_router(settings))
    await bot.set_my_commands(COMMANDS)

    try:
        await dp.start_polling(bot)
    finally:
        await bot.session.close()
        await engine.dispose()


if __name__ == "__main__":
    asyncio.run(main())
