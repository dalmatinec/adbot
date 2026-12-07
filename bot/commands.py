"""Меню команд: у всех только /start, у владельцев ещё /admin (видно только им)."""

from __future__ import annotations

from aiogram import Bot
from aiogram.exceptions import TelegramBadRequest
from aiogram.types import BotCommand, BotCommandScopeAllPrivateChats, BotCommandScopeChat

PUBLIC = [BotCommand(command="start", description="Мои рассылки")]
OWNER = [BotCommand(command="admin", description="Панель"), BotCommand(command="start", description="Мои рассылки")]
_done: set[int] = set()


async def set_public(bot: Bot) -> None:
    await bot.set_my_commands(PUBLIC, scope=BotCommandScopeAllPrivateChats())


async def set_owner(bot: Bot, owner_id: int) -> None:
    """Если владелец ещё не писал боту, Telegram не даст поставить меню: попробуем, когда напишет."""
    if owner_id in _done:
        return
    try:
        await bot.set_my_commands(OWNER, scope=BotCommandScopeChat(chat_id=owner_id))
        _done.add(owner_id)
    except TelegramBadRequest:
        pass
