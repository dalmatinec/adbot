"""Бэкап базы в канал-хранилище: каждый день в 04:00 и по кнопке. В личку ничего не отправляется."""

from __future__ import annotations

import asyncio
import gzip
import logging
import os
import time
from datetime import datetime, timedelta

from aiogram import Bot
from aiogram.types import BufferedInputFile

from bot.config import Config
from bot.db import Database

log = logging.getLogger(__name__)
HOUR = 4


async def make_backup(bot: Bot, db: Database, config: Config) -> bool:
    storage = db.storage_id
    if storage is None:
        return False
    path = os.path.join(os.path.dirname(config.db_path) or ".", "backup.tmp.db")
    if os.path.exists(path):
        os.remove(path)
    try:
        await db.snapshot(path)
        with open(path, "rb") as f:
            data = gzip.compress(f.read(), compresslevel=9)
    finally:
        if os.path.exists(path):
            os.remove(path)
    s = await db.stats()
    now = datetime.now(config.tz)
    await bot.send_document(
        storage, BufferedInputFile(data, filename=f"adbot-{now:%Y-%m-%d}.db.gz"), disable_notification=True,
        caption=f"💾 Бэкап базы {now:%d.%m.%Y %H:%M}\nПартнёров: {s['partners']}, рассылок: {s['mailings']}")
    return True


async def daily(bot: Bot, db: Database, config: Config) -> None:
    while True:
        now = datetime.now(config.tz)
        run_at = now.replace(hour=HOUR, minute=0, second=0, microsecond=0)
        if run_at <= now:
            run_at += timedelta(days=1)
        await asyncio.sleep((run_at - now).total_seconds())
        started = time.time()
        try:
            await db.clean_keys()
            await make_backup(bot, db, config)
        except Exception:
            log.exception("ежедневный бэкап не удался")
        await asyncio.sleep(max(0, 60 - (time.time() - started)))
