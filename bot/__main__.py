"""Запуск: python -m bot"""

from __future__ import annotations

import asyncio
import logging
import os

from aiogram import Bot, Dispatcher
from aiogram.client.session.aiohttp import AiohttpSession
from aiogram.exceptions import TelegramBadRequest, TelegramNetworkError, TelegramServerError, TelegramUnauthorizedError
from aiogram.fsm.storage.memory import MemoryStorage
from aiogram.types import BotCommand, BotCommandScopeAllPrivateChats, BotCommandScopeChat

from bot.config import Config
from bot.db import Database
from bot.handlers import build_router
from bot.antispam import AntiSpam
from bot.backup import daily
from bot.scheduler import Scheduler
from bot.watchdog import heartbeat, notify

log = logging.getLogger("bot")


def build_dispatcher(config: Config, db: Database) -> Dispatcher:
    dp = Dispatcher(storage=MemoryStorage())
    spam = AntiSpam(config.owner_ids)
    dp.message.outer_middleware(spam)
    dp.callback_query.outer_middleware(spam)
    dp["antispam"] = spam
    dp.include_router(build_router(config.owner_ids))
    dp["db"] = db
    dp["config"] = config

    @dp.errors()
    async def on_error(event) -> bool:
        # любая ошибка в обработчике только пишется в лог: бот продолжает работать
        log.exception("ошибка при обработке обновления", exc_info=event.exception)
        return True
    return dp


async def set_commands(bot: Bot, config: Config) -> None:
    await bot.set_my_commands([BotCommand(command="start", description="Мои рассылки")],
                              scope=BotCommandScopeAllPrivateChats())
    for owner in config.owner_ids:
        try:
            await bot.set_my_commands([BotCommand(command="admin", description="Панель"),
                                       BotCommand(command="start", description="Мои рассылки")],
                                      scope=BotCommandScopeChat(chat_id=owner))
        except TelegramBadRequest:
            pass


async def wait_for_telegram(bot: Bot):
    delay = 5
    while True:
        try:
            return await bot.get_me()
        except TelegramUnauthorizedError:
            raise SystemExit("Telegram не принял токен: проверьте BOT_TOKEN в .env") from None
        except (TelegramNetworkError, TelegramServerError, OSError, asyncio.TimeoutError) as exc:
            log.warning("нет связи с Telegram: %s, повтор через %s сек", exc, delay)
            await asyncio.sleep(delay)
            delay = min(delay * 2, 60)


async def main() -> None:
    logging.basicConfig(level=os.environ.get("LOG_LEVEL", "INFO"),
                        format="%(asctime)s %(levelname)s %(name)s: %(message)s")
    config = Config.from_env()
    db = Database(config.db_path)
    await db.connect()
    bot = Bot(config.bot_token, session=AiohttpSession(proxy=config.proxy))
    dp = build_dispatcher(config, db)
    scheduler = Scheduler(bot, db, config.tz, config.owner_ids)
    notify("READY=1")                                  # systemd: бот запущен, сторож начинает следить
    tasks = [asyncio.create_task(heartbeat(scheduler))]
    try:
        me = await wait_for_telegram(bot)
        log.info("бот @%s запущен, чат: %s", me.username, db.get("group_title") or "не подключён")
        try:
            await set_commands(bot, config)
        except (TelegramNetworkError, TelegramServerError) as exc:
            log.warning("меню команд не обновлено: %s", exc)
        scheduler.start()
        tasks.append(asyncio.create_task(daily(bot, db, config)))
        await dp.start_polling(bot, allowed_updates=dp.resolve_used_update_types())
    finally:
        for t in tasks:
            t.cancel()
        await db.close()
        await bot.session.close()


if __name__ == "__main__":
    asyncio.run(main())
