"""Рабочий чат: /setgroup владельцем."""

from __future__ import annotations

from aiogram import Bot, F, Router
from aiogram.exceptions import TelegramBadRequest
from aiogram.filters import Command
from aiogram.types import Message

from bot.config import Config
from bot.db import Database

router = Router(name="group")
router.message.filter(F.chat.type.in_({"group", "supergroup"}))


@router.message(F.migrate_to_chat_id)
async def on_migrate(message: Message, db: Database) -> None:
    if message.chat.id == db.group_id:
        await db.set("group_id", str(message.migrate_to_chat_id))


@router.message(Command("setgroup"))
async def cmd_setgroup(message: Message, bot: Bot, db: Database, config: Config) -> None:
    if not message.from_user or message.from_user.id not in config.owner_ids:
        return
    await db.set("group_id", str(message.chat.id))
    await db.set("group_title", message.chat.title or "")
    text = "✅ Чат подключён. Реклама партнёров будет приходить сюда."
    try:
        me = await bot.get_chat_member(message.chat.id, bot.id)
        if me.status != "administrator" or not getattr(me, "can_delete_messages", False):
            text += "\n\nСделайте бота админом с правом удалять сообщения, чтобы он убирал старую рекламу."
    except TelegramBadRequest:
        pass
    await message.reply(text)
