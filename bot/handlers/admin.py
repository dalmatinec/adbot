"""Панель владельца: /admin в личке. Ключи, партнёры, очередь, настройки, запросы ключа."""

from __future__ import annotations

import contextlib
from datetime import datetime

from aiogram import Bot, F, Router
from aiogram.exceptions import TelegramBadRequest
from aiogram.filters import Command, StateFilter
from aiogram.fsm.context import FSMContext
from aiogram.fsm.state import State, StatesGroup
from aiogram.types import CallbackQuery, Message

from bot import commands
from bot import storage as store_mod
from bot.backup import make_backup
from bot.config import Config
from bot.db import Database
from bot.handlers.partner import home
from bot.ui import PARTNER_KB, btn, column, esc, kb, plural, show

router = Router(name="admin")

INTERVALS = [15, 30, 45, 60, 90, 120, 180, 240, 360]
GAPS = [0, 10, 20, 30, 60, 120]
QUIET = ["", "0-8", "1-8", "2-9", "23-8"]
SLOTS = [1, 2, 3, 4, 5, 10]


class A(StatesGroup):
    contact = State()
    chat = State()
    storage = State()


def _next(values: list, cur):
    return values[(values.index(cur) + 1) % len(values)] if cur in values else values[0]


def quiet_text(q: str) -> str:
    if not q:
        return "выключены"
    a, b = q.split("-")
    return f"с {int(a):02d}:00 до {int(b):02d}:00"


BACK = btn("⬅️ Назад", "o:menu")


# ---------- главное ----------

async def menu(target, db: Database) -> None:
    s = await db.stats()
    store = (f"<b>{esc(db.get('storage_title')) or 'канал'}</b>" if db.storage_id
             else "не подключено. Нажмите 📦 Хранилище")
    chat = (f"<b>{esc(db.get('group_title')) or 'без названия'}</b>" if db.group_id
            else "не подключён. Нажмите 💬 Чат")
    text = (f"⚙️ <b>Панель</b>\n\n"
            f"Чат: {chat}\n"
            f"Хранилище: {store}\n"
            f"Каждые {db.num('interval')} мин, пауза {db.num('gap')} сек\n"
            f"Тихие часы: {quiet_text(db.get('quiet'))}\n"
            f"Партнёров: {s['partners_on']}, рассылок идёт: {s['running']}")
    if s["requests"]:
        text += f"\n\n🔑 Запросов ключа: {s['requests']}"
    await show(target, text, kb([
        [btn("🔑 Создать ключ", "o:key", "primary")],
        [btn("👥 Партнёры", "o:partners"), btn("📋 Очередь", "o:queue")],
        [btn("💬 Чат", "o:chat"), btn("📦 Хранилище", "o:storage")],
        [btn("⚙️ Настройки", "o:set"), btn("🔄 Обновить", "o:menu")],
    ]))


@router.message(Command("admin"))
async def cmd_admin(message: Message, state: FSMContext, bot: Bot, db: Database) -> None:
    await state.clear()
    await commands.set_owner(bot, message.from_user.id)
    await menu(message, db)


@router.callback_query(F.data == "o:menu")
async def cb_menu(cb: CallbackQuery, state: FSMContext, db: Database) -> None:
    await state.clear()
    await menu(cb, db)


# ---------- ключи и запросы ----------

@router.callback_query(F.data == "o:key")
async def cb_key(cb: CallbackQuery, bot: Bot, db: Database) -> None:
    slots = db.num("slots")
    key = await db.new_key(slots)
    me = await bot.me()
    await show(cb, f"🔑 Ключ на {slots} {plural(slots, 'рассылку', 'рассылки', 'рассылок')}\n\n"
                   f"<code>{key}</code>\n\nИли ссылка:\nhttps://t.me/{me.username}?start={key}\n\n"
                   "Одноразовый, действует 7 дней.",
               kb([[btn("🔑 Ещё ключ", "o:key"), BACK]]))


@router.callback_query(F.data.startswith("o:give:") | F.data.startswith("o:deny:"))
async def cb_answer_request(cb: CallbackQuery, bot: Bot, db: Database, config: Config) -> None:
    uid = int(cb.data.split(":")[2])
    req = await db.request(uid)
    if req is None:
        await cb.answer("Запрос уже обработан")
        with contextlib.suppress(TelegramBadRequest):
            await cb.message.edit_reply_markup(reply_markup=None)
        return
    give = cb.data.startswith("o:give:")
    who = esc(req["name"]) + (f" @{req['username']}" if req["username"] else "")
    if give:
        await db.add_partner(uid, req["name"], req["username"], db.num("slots"))
        with contextlib.suppress(Exception):
            await bot.send_message(uid, "✅ Доступ открыт", reply_markup=PARTNER_KB)
            await home(_Target(bot, uid), db, config)
    else:
        await db.drop_request(uid)
        with contextlib.suppress(Exception):
            await bot.send_message(uid, "Запрос ключа отклонён.")
    await cb.answer("Готово")
    with contextlib.suppress(TelegramBadRequest):
        await cb.message.edit_text(f"🔑 {who}\n\n{'✅ Доступ выдан' if give else '❌ Отклонено'}", parse_mode="HTML")


class _Target:
    """Чтобы показать кабинет человеку, который сейчас ничего не нажимал."""
    def __init__(self, bot: Bot, uid: int) -> None:
        self.bot, self.from_user = bot, type("U", (), {"id": uid})()

    async def answer(self, text: str, **kw):
        return await self.bot.send_message(self.from_user.id, text, **kw)


# ---------- партнёры ----------

@router.callback_query(F.data == "o:partners")
async def cb_partners(cb: CallbackQuery, db: Database) -> None:
    rows = await db.partner_list()
    if not rows:
        return await show(cb, "👥 Партнёров пока нет\n\nСоздайте ключ и отправьте его партнёру.",
                          kb([[btn("🔑 Создать ключ", "o:key", "primary")], [BACK]]))
    buttons = column([btn(("🟢 " if r["active"] else "⛔ ") + (r["name"] or str(r["user_id"]))[:30]
                          + f"  {r['running']}/{r['n']}", f"o:p:{r['user_id']}") for r in rows[:40]])
    await show(cb, f"👥 <b>Партнёры</b> {len(rows)}\n\nЦифры: идёт и всего рассылок.", kb(buttons + [[BACK]]))


async def partner_card(target, db: Database, uid: int) -> None:
    p = await db.partner(uid)
    if p is None:
        return await cb_partners(target, db)
    rows = await db.mailings(uid)
    running = sum(r["active"] for r in rows)
    text = (f"👤 <b>{esc(p['name']) or uid}</b>" + (f" @{esc(p['username'])}" if p["username"] else "") +
            f"\nID <code>{uid}</code>\n\nРассылок: {len(rows)} из {p['slots']}, идёт {running}" +
            ("" if p["active"] else "\n\n⛔ Доступ отключён"))
    toggle = (btn("⛔ Отключить", f"o:poff:{uid}", "danger") if p["active"]
              else btn("✅ Включить", f"o:pon:{uid}", "success"))
    await show(target, text, kb([
        [btn("➖ Место", f"o:slot-:{uid}"), btn("➕ Место", f"o:slot+:{uid}")],
        [toggle],
        [btn("🗑 Удалить", f"o:pdel:{uid}")],
        [btn("⬅️ Партнёры", "o:partners")],
    ]))


@router.callback_query(F.data.startswith("o:p:"))
async def cb_partner(cb: CallbackQuery, db: Database) -> None:
    await partner_card(cb, db, int(cb.data.split(":")[2]))


@router.callback_query(F.data.startswith("o:slot"))
async def cb_slot(cb: CallbackQuery, db: Database) -> None:
    op, uid = cb.data.split(":")[1], int(cb.data.split(":")[2])
    p = await db.partner(uid)
    if p:
        await db.set_slots(uid, p["slots"] + (1 if op == "slot+" else -1))
    await partner_card(cb, db, uid)


@router.callback_query(F.data.startswith("o:poff:") | F.data.startswith("o:pon:"))
async def cb_partner_toggle(cb: CallbackQuery, bot: Bot, db: Database) -> None:
    uid = int(cb.data.split(":")[2])
    on = cb.data.startswith("o:pon:")
    await db.set_partner_active(uid, on)
    with contextlib.suppress(Exception):
        await bot.send_message(uid, "✅ Доступ снова открыт" if on
                               else "⛔ Доступ закрыт, рассылки остановлены.")
    await partner_card(cb, db, uid)


@router.callback_query(F.data.startswith("o:pdel:"))
async def cb_partner_del(cb: CallbackQuery, db: Database) -> None:
    uid = int(cb.data.split(":")[2])
    await show(cb, "Удалить партнёра вместе со всеми рассылками?", kb([[
        btn("🗑 Удалить", f"o:pdelok:{uid}", "danger"), btn("⬅️ Нет", f"o:p:{uid}")]]))


@router.callback_query(F.data.startswith("o:pdelok:"))
async def cb_partner_del_ok(cb: CallbackQuery, db: Database) -> None:
    await db.delete_partner(int(cb.data.split(":")[2]))
    await cb.answer("Партнёр удалён")
    await cb_partners(cb, db)


# ---------- очередь ----------

@router.callback_query(F.data == "o:queue")
async def cb_queue(cb: CallbackQuery, db: Database, config: Config) -> None:
    rows = await db.queue()
    if not rows:
        return await show(cb, "📋 Очередь пуста", kb([[BACK]]))
    lines = ["📋 <b>Очередь</b>", ""]
    for r in rows[:20]:
        t = datetime.fromtimestamp(r["next_at"], config.tz).strftime("%H:%M")
        lines.append(f"{t} {esc(r['name'] or str(r['user_id']))}: {esc(r['title'])}")
    buttons = column([btn(f"⏸ {r['title']}", f"o:mstop:{r['id']}") for r in rows[:20]])
    await show(cb, "\n".join(lines) + "\n\nНажмите на рассылку, чтобы остановить её.", kb(buttons + [[BACK]]))


@router.callback_query(F.data.startswith("o:mstop:"))
async def cb_mstop(cb: CallbackQuery, bot: Bot, db: Database, config: Config) -> None:
    m = await db.mailing(int(cb.data.split(":")[2]))
    if m:
        await db.set_running(m["id"], False)
        with contextlib.suppress(Exception):
            await bot.send_message(m["user_id"], f"⏸ Рассылку остановил владелец: {m['title']}")
    await cb_queue(cb, db, config)


# ---------- чат ----------

async def chat_screen(target, db: Database, state: FSMContext, note: str = "") -> None:
    await state.set_state(A.chat)
    cur = (f"<b>{esc(db.get('group_title')) or 'без названия'}</b>\nID <code>{db.group_id}</code>" if db.group_id
           else "не подключён")
    await show(target, f"{note}💬 <b>Чат для рекламы</b>\n\nСейчас: {cur}\n\n"
                       "Два способа подключить:\n"
                       "1. Отправьте сюда ID чата, например <code>-1001234567890</code>\n"
                       "2. Или напишите /setgroup в самом чате\n\n"
                       "Бот должен быть в чате админом с правом удалять сообщения.\n"
                       "ID видно в веб-версии Telegram: откройте чат, он в адресной строке.",
               kb([[BACK]]))


@router.callback_query(F.data == "o:chat")
async def cb_chat(cb: CallbackQuery, state: FSMContext, db: Database) -> None:
    await chat_screen(cb, db, state)


@router.message(A.chat, F.text, ~F.text.startswith("/"))
async def on_chat_id(message: Message, state: FSMContext, bot: Bot, db: Database) -> None:
    raw = message.text.strip().replace("https://t.me/", "@").split()[0]
    if raw.lstrip("-").isdigit():
        ref: int | str = int(raw)
        if ref > 0:                                   # прислали ID без -100
            ref = int(f"-100{ref}")
    elif raw.startswith("@"):
        ref = raw
    else:
        return await message.answer("Нужен ID чата, например -1001234567890, или @username публичного чата.")
    try:
        chat = await bot.get_chat(ref)
        me = await bot.get_chat_member(chat.id, bot.id)
    except TelegramBadRequest:
        return await message.answer("Бот не видит этот чат. Добавьте бота в чат и отправьте ID ещё раз.")
    if chat.type not in ("group", "supergroup"):
        return await message.answer("Это не группа. Отправьте ID группового чата.")
    if me.status in ("left", "kicked"):
        return await message.answer("Бота нет в этом чате. Добавьте его админом и отправьте ID ещё раз.")
    await db.set("group_id", str(chat.id))
    await db.set("group_title", chat.title or "")
    note = "✅ Чат подключён\n\n"
    if me.status != "administrator" or not getattr(me, "can_delete_messages", False):
        note = "✅ Чат подключён\nДайте боту право удалять сообщения, чтобы он убирал старую рекламу.\n\n"
    await chat_screen(message, db, state, note)


# ---------- хранилище ----------

async def storage_screen(target, db: Database, state: FSMContext, note: str = "") -> None:
    await state.set_state(A.storage)
    cur = (f"<b>{esc(db.get('storage_title')) or 'канал'}</b>\nID <code>{db.storage_id}</code>" if db.storage_id
           else "не подключено")
    await show(target, f"{note}📦 <b>Хранилище</b>\n\nСейчас: {cur}\n\n"
                       "Приватный канал, где лежат посты партнёров и ежедневный бэкап базы. "
                       "Если бота заблокируют, новый бот возьмёт посты отсюда, и рассылки продолжатся.\n\n"
                       "1. Создайте приватный канал\n2. Добавьте бота админом с правом публиковать\n"
                       "3. Отправьте сюда ID канала, например <code>-1001234567890</code>",
               kb([[BACK]]))


@router.callback_query(F.data == "o:storage")
async def cb_storage(cb: CallbackQuery, state: FSMContext, db: Database) -> None:
    await storage_screen(cb, db, state)


@router.message(A.storage, F.text, ~F.text.startswith("/"))
async def on_storage_id(message: Message, state: FSMContext, bot: Bot, db: Database) -> None:
    raw = message.text.strip().split()[0]
    if not raw.lstrip("-").isdigit():
        return await message.answer("Нужен ID канала, например -1001234567890.")
    ref = int(raw) if int(raw) < 0 else int(f"-100{raw}")
    try:
        chat = await bot.get_chat(ref)
        me = await bot.get_chat_member(chat.id, bot.id)
    except TelegramBadRequest:
        return await message.answer("Бот не видит этот канал. Добавьте бота админом и отправьте ID ещё раз.")
    if chat.type not in ("channel", "supergroup"):
        return await message.answer("Нужен канал (или супергруппа). В обычной группе посты не переживут замену бота.")
    if me.status != "administrator" or (chat.type == "channel" and not getattr(me, "can_post_messages", False)):
        return await message.answer("Бот должен быть админом с правом публиковать. Дайте права и отправьте ID ещё раз.")
    await db.set("storage_id", str(chat.id))
    await db.set("storage_title", chat.title or "")
    moved, failed = await store_mod.migrate(bot, db)
    note = "✅ Хранилище подключено\n"
    if moved or failed:
        note += f"Перенесено постов: {moved}" + (f", не удалось: {failed}" if failed else "") + "\n"
    await storage_screen(message, db, state, note + "\n")


# ---------- настройки ----------

async def settings(target, db: Database) -> None:
    contact = db.get("contact")
    await show(target, "⚙️ <b>Настройки</b>\n\nНажмите на кнопку, чтобы поменять значение.", kb([
        [btn(f"⏱ Каждые {db.num('interval')} мин", "o:s:interval")],
        [btn(f"⏳ Пауза между рекламами {db.num('gap')} сек", "o:s:gap")],
        [btn(f"🌙 Тихие часы {quiet_text(db.get('quiet'))}", "o:s:quiet")],
        [btn("🗑 Старую рекламу удалять" if db.num("delete_old") else "🗑 Старую рекламу оставлять", "o:s:delete_old")],
        [btn(f"📦 Мест у нового партнёра {db.num('slots')}", "o:s:slots")],
        [btn(f"💬 Контакт {('@' + contact.lstrip('@')) if contact else 'не задан'}", "o:contact")],
        [btn("💾 Бэкап сейчас", "o:backup")],
        [BACK],
    ]))


@router.callback_query(F.data == "o:set")
async def cb_settings(cb: CallbackQuery, state: FSMContext, db: Database) -> None:
    await state.clear()
    await settings(cb, db)


@router.callback_query(F.data.startswith("o:s:"))
async def cb_setting(cb: CallbackQuery, db: Database) -> None:
    key = cb.data.split(":")[2]
    if key == "interval":
        await db.set(key, str(_next(INTERVALS, db.num(key))))
    elif key == "gap":
        await db.set(key, str(_next(GAPS, db.num(key))))
    elif key == "quiet":
        await db.set(key, _next(QUIET, db.get(key)))
    elif key == "slots":
        await db.set(key, str(_next(SLOTS, db.num(key))))
    elif key == "delete_old":
        await db.set(key, "0" if db.num(key) else "1")
    await settings(cb, db)


@router.callback_query(F.data == "o:backup")
async def cb_backup(cb: CallbackQuery, bot: Bot, db: Database, config: Config) -> None:
    if db.storage_id is None:
        return await cb.answer("Сначала подключите хранилище", show_alert=True)
    try:
        ok = await make_backup(bot, db, config)
    except Exception as exc:
        return await cb.answer(f"Бэкап не удался: {exc}"[:190], show_alert=True)
    await cb.answer("💾 Бэкап отправлен в хранилище" if ok else "Хранилище не подключено", show_alert=True)


@router.callback_query(F.data == "o:contact")
async def cb_contact(cb: CallbackQuery, state: FSMContext) -> None:
    await state.set_state(A.contact)
    await show(cb, "💬 Отправьте @username для кнопки Связаться на стартовом экране.\n"
                   "Отправьте - чтобы убрать кнопку.", kb([[btn("⬅️ Назад", "o:set")]]))


@router.message(A.contact, F.text, ~F.text.startswith("/"))
async def on_contact(message: Message, state: FSMContext, db: Database) -> None:
    text = message.text.strip()
    value = "" if text == "-" else text.replace("https://t.me/", "").lstrip("@").split()[0][:32]
    await db.set("contact", value)
    await state.clear()
    await settings(message, db)


@router.message(StateFilter(A), ~F.text.startswith("/"))
async def on_unexpected(message: Message) -> None:
    await message.answer("Отправьте текстом или нажмите Назад.")
