"""Канал-хранилище: посты партнёров лежат в приватном канале, а не в переписке партнёра с ботом.

Зачем: если бота забанят, новый бот не увидит переписку партнёров со старым. А канал общий: новый бот
добавляется туда админом и пересылает те же посты по тем же номерам. В канале пост выглядит как пост
канала с шапкой первоисточника («Переслано из …»), имя бота нигде не видно.
"""

from __future__ import annotations

import json
import logging

from aiogram import Bot
from aiogram.exceptions import TelegramBadRequest, TelegramForbiddenError

from bot.db import Database

log = logging.getLogger(__name__)


async def store(bot: Bot, db: Database, user_id: int, ids: list[int]) -> tuple[list[int], int]:
    """Кладёт пост в хранилище. Возвращает (номера, откуда пересылать). Без хранилища: чат партнёра."""
    storage = db.storage_id
    if storage is None:
        return ids, 0
    try:
        sent = await bot.forward_messages(storage, user_id, ids, disable_notification=True)
    except (TelegramBadRequest, TelegramForbiddenError) as exc:
        log.warning("не положил пост в хранилище, рассылка пойдёт из чата партнёра: %s", exc)
        return ids, 0
    return [m.message_id for m in sent], storage


async def migrate(bot: Bot, db: Database) -> tuple[int, int]:
    """Переносит в хранилище посты, которые ещё лежат в чатах партнёров. Возвращает (перенесено, не вышло)."""
    storage = db.storage_id
    if storage is None:
        return 0, 0
    moved = failed = 0
    for row in await db.not_in_storage(storage):
        source = row["from_chat"] or row["user_id"]
        try:
            sent = await bot.forward_messages(storage, source, json.loads(row["msg_ids"]), disable_notification=True)
        except (TelegramBadRequest, TelegramForbiddenError):
            failed += 1
            continue
        await db.move_post(row["id"], [m.message_id for m in sent], storage)
        moved += 1
    return moved, failed
