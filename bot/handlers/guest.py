"""Кто ещё не партнёр: старт, ввод ключа, запрос ключа через бота."""

from __future__ import annotations

import re
import time

from aiogram import Bot, F, Router
from aiogram.filters import CommandObject, CommandStart
from aiogram.fsm.context import FSMContext
from aiogram.types import CallbackQuery, Message

from bot import commands
from bot.config import Config
from bot.db import Database
from bot.handlers.partner import home
from bot.ui import PARTNER_KB, btn, esc, kb, show

router = Router(name="guest")
router.message.filter(F.chat.type == "private")

KEY_RE = re.compile(r"^[A-Za-z0-9]{6,12}$")
_wrong: dict[int, list[float]] = {}     # неверные ключи: после 5 за час бот перестаёт их принимать
_answered: dict[int, float] = {}        # чтобы не отвечать на каждое сообщение постороннего


def start_screen(db: Database, config: Config, user_id: int) -> tuple[str, object]:
    chat = db.get("group_title")
    text = (f"👋 Бот для рекламы в чате <b>{esc(chat)}</b>\n\n" if chat else "👋 Бот для рекламы в нашем чате\n\n")
    text += "Отправьте ключ доступа.\nКлюч выдаёт владелец чата."
    if user_id in config.owner_ids:
        text += "\n\nПанель: /admin"
    rows = [[btn("🔑 Запросить ключ", "g:req")]]
    contact = db.get("contact").lstrip("@")
    if contact:
        rows.append([btn("💬 Связаться", url=f"https://t.me/{contact}")])
    return text, kb(rows)


def _blocked(user_id: int) -> bool:
    now = time.time()
    tries = [t for t in _wrong.get(user_id, []) if now - t < 3600]
    _wrong[user_id] = tries
    return len(tries) >= 5


async def try_key(message: Message, key: str, db: Database, config: Config) -> bool:
    u = message.from_user
    if _blocked(u.id):
        return True                              # молчим: перебор ключей
    slots = await db.use_key(key, u.id)
    if slots is None:
        _wrong.setdefault(u.id, []).append(time.time())
        await message.answer("❌ Ключ не подошёл\nПроверьте и отправьте ещё раз.")
        return True
    await db.add_partner(u.id, u.full_name, u.username or "", slots)
    await message.answer("✅ Ключ принят", reply_markup=PARTNER_KB)
    await home(message, db, config)
    return True


@router.message(CommandStart())
async def cmd_start(message: Message, command: CommandObject, state: FSMContext, bot: Bot, db: Database,
                    config: Config) -> None:
    await state.clear()
    if message.from_user.id in config.owner_ids:
        await commands.set_owner(bot, message.from_user.id)
    if command.args and KEY_RE.match(command.args):
        await try_key(message, command.args, db, config)
        return
    text, markup = start_screen(db, config, message.from_user.id)
    await show(message, text, markup)


@router.message(F.text.regexp(KEY_RE.pattern))
async def on_key(message: Message, db: Database, config: Config) -> None:
    await try_key(message, message.text, db, config)


@router.message()
async def on_other(message: Message, db: Database, config: Config) -> None:
    uid = message.from_user.id
    if time.time() - _answered.get(uid, 0) < 60:
        return
    _answered[uid] = time.time()
    text, markup = start_screen(db, config, uid)
    await show(message, text, markup)


@router.callback_query(F.data == "g:req")
async def cb_request(cb: CallbackQuery, bot: Bot, db: Database, config: Config) -> None:
    u = cb.from_user
    if db.is_partner(u.id):
        return await cb.answer("Доступ уже открыт, нажмите /start")
    if not await db.add_request(u.id, u.full_name, u.username or ""):
        return await cb.answer("Запрос уже отправлен, ответ придёт сюда", show_alert=True)
    who = f"{esc(u.full_name)}" + (f" @{u.username}" if u.username else "") + f"\nID <code>{u.id}</code>"
    for owner in config.owner_ids:
        try:
            await bot.send_message(owner, f"🔑 Запрос ключа\n\n{who}", parse_mode="HTML", reply_markup=kb([
                [btn("✅ Выдать", f"o:give:{u.id}", "success")], [btn("❌ Отклонить", f"o:deny:{u.id}", "danger")]]))
        except Exception:
            pass
    await show(cb, "✅ Запрос отправлен\n\nКогда владелец одобрит, доступ откроется здесь.")
