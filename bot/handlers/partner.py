"""Кабинет партнёра: переслал пост, запустил, остановил, заменил, удалил."""

from __future__ import annotations

import asyncio
import time
from datetime import datetime

from aiogram import Bot, F, Router
from aiogram.filters import CommandStart
from aiogram.filters.base import Filter
from aiogram.fsm.context import FSMContext
from aiogram.fsm.state import State, StatesGroup
from aiogram.types import CallbackQuery, Message

from bot.config import Config
from bot.db import Database
from bot.ui import btn, esc, kb, pairs, plural, show, title_of

router = Router(name="partner")


class IsPartner(Filter):
    async def __call__(self, event, db: Database) -> bool:
        user = getattr(event, "from_user", None)
        return bool(user) and user.id in db.partners


router.message.filter(F.chat.type == "private", IsPartner())
router.callback_query.filter(IsPartner())


class P(StatesGroup):
    replace = State()


# альбом приходит несколькими сообщениями: собираем их секунду и считаем одним постом
_albums: dict[tuple[int, str], list[Message]] = {}


# ---------- экраны ----------

async def home(target, db: Database) -> None:
    uid = target.from_user.id
    p = await db.partner(uid)
    rows = await db.mailings(uid)
    if not rows:
        text = "📣 Рассылок пока нет\n\nПерешлите сюда пост для рекламы."
    else:
        lines = [f"📣 <b>Ваши рассылки</b> {len(rows)} из {p['slots']}", ""]
        lines += [("🟢 " if r["active"] else "⏸ ") + esc(r["title"]) for r in rows]
        lines += ["", "Новая рассылка: перешлите пост."]
        text = "\n".join(lines)
    buttons = pairs([btn(("🟢 " if r["active"] else "⏸ ") + r["title"][:20], f"p:m:{r['id']}") for r in rows])
    if len(rows) < p["slots"]:
        buttons.append([btn("➕ Создать рассылку", "p:new")])
    await show(target, text, kb(buttons))


def _when(ts: int, config: Config) -> str:
    if ts <= time.time() + 5:
        return "скоро"
    return datetime.fromtimestamp(ts, config.tz).strftime("%H:%M")


async def mailing_screen(target, db: Database, config: Config, mailing_id: int) -> None:
    m = await db.mailing(mailing_id)
    if m is None or m["user_id"] != target.from_user.id:
        return await home(target, db)
    times = f"Отправлено {m['sent']} {plural(m['sent'], 'раз', 'раза', 'раз')}"
    if m["active"]:
        text = (f"🟢 <b>{esc(m['title'])}</b>\n\nКаждые {db.num('interval')} минут\n"
                f"Следующая {_when(m['next_at'], config)}\n{times}")
        toggle = btn("⏸ Остановить", f"p:stop:{m['id']}", "danger")
    else:
        text = f"⏸ <b>{esc(m['title'])}</b>\n\nОстановлена\n{times}"
        toggle = btn("▶️ Запустить", f"p:run:{m['id']}", "success")
    await show(target, text, kb([
        [toggle, btn("🔄 Заменить пост", f"p:rep:{m['id']}")],
        [btn("🗑 Удалить", f"p:del:{m['id']}"), btn("⬅️ Назад", "p:home")],
    ]))


# ---------- команды и кнопки ----------

@router.message(CommandStart())
async def cmd_start(message: Message, state: FSMContext, db: Database) -> None:
    await state.clear()
    if not db.is_partner(message.from_user.id):
        return await message.answer("Доступ закрыт. Обратитесь к владельцу чата.")
    await home(message, db)


@router.callback_query(F.data == "p:home")
async def cb_home(cb: CallbackQuery, state: FSMContext, db: Database) -> None:
    await state.clear()
    await home(cb, db)


@router.callback_query(F.data == "p:new")
async def cb_new(cb: CallbackQuery, state: FSMContext) -> None:
    await state.clear()
    await show(cb, "Перешлите сюда пост для рекламы.", kb([[btn("⬅️ Назад", "p:home")]]))


async def _own(cb: CallbackQuery, db: Database):
    if not db.is_partner(cb.from_user.id):
        await cb.answer("Доступ закрыт", show_alert=True)
        return None
    m = await db.mailing(int(cb.data.split(":")[2]))
    if m is None or m["user_id"] != cb.from_user.id:
        await cb.answer("Рассылка не найдена")
        return None
    return m


@router.callback_query(F.data.startswith("p:m:"))
async def cb_mailing(cb: CallbackQuery, state: FSMContext, db: Database, config: Config) -> None:
    await state.clear()
    if await _own(cb, db):
        await mailing_screen(cb, db, config, int(cb.data.split(":")[2]))


@router.callback_query(F.data.startswith("p:run:") | F.data.startswith("p:stop:"))
async def cb_toggle(cb: CallbackQuery, db: Database, config: Config) -> None:
    m = await _own(cb, db)
    if m:
        await db.set_running(m["id"], cb.data.startswith("p:run:"))
        await mailing_screen(cb, db, config, m["id"])


@router.callback_query(F.data.startswith("p:rep:"))
async def cb_replace(cb: CallbackQuery, state: FSMContext, db: Database) -> None:
    m = await _own(cb, db)
    if m:
        await state.set_state(P.replace)
        await state.update_data(mailing=m["id"])
        await show(cb, "Перешлите новый пост.\nРасписание и счётчик сохранятся.", kb([[btn("⬅️ Назад", f"p:m:{m['id']}")]]))


@router.callback_query(F.data.startswith("p:del:"))
async def cb_delete(cb: CallbackQuery, db: Database) -> None:
    m = await _own(cb, db)
    if m:
        await show(cb, f"Удалить рассылку <b>{esc(m['title'])}</b>?", kb([[
            btn("🗑 Удалить", f"p:delok:{m['id']}", "danger"), btn("⬅️ Нет", f"p:m:{m['id']}")]]))


@router.callback_query(F.data.startswith("p:delok:"))
async def cb_delete_ok(cb: CallbackQuery, db: Database) -> None:
    m = await _own(cb, db)
    if m:
        await db.delete_mailing(m["id"])
        await cb.answer("Рассылка удалена")
        await home(cb, db)


@router.callback_query(F.data == "p:launch")
async def cb_launch(cb: CallbackQuery, state: FSMContext, db: Database, config: Config) -> None:
    draft = (await state.get_data()).get("draft")
    await state.clear()
    if not draft or not db.is_partner(cb.from_user.id):
        return await cb.answer("Перешлите пост ещё раз", show_alert=True)
    p = await db.partner(cb.from_user.id)
    if await db.count_mailings(cb.from_user.id) >= p["slots"]:
        return await cb.answer("Все места заняты. Удалите ненужную рассылку.", show_alert=True)
    mailing_id = await db.add_mailing(cb.from_user.id, draft["title"], draft["ids"])
    await db.set_running(mailing_id, True)
    await cb.answer("Рассылка запущена")
    await mailing_screen(cb, db, config, mailing_id)


# ---------- пост ----------

@router.message()
async def on_post(message: Message, state: FSMContext, bot: Bot, db: Database, config: Config) -> None:
    if not db.is_partner(message.from_user.id):
        return await message.answer("Доступ закрыт. Обратитесь к владельцу чата.")
    if message.media_group_id:
        key = (message.from_user.id, message.media_group_id)
        first = key not in _albums
        _albums.setdefault(key, []).append(message)
        if not first:
            return
        await asyncio.sleep(1.2)
        parts = sorted(_albums.pop(key), key=lambda m: m.message_id)
        await _accept(parts, state, db, config)
    else:
        await _accept([message], state, db, config)


async def _accept(parts: list[Message], state: FSMContext, db: Database, config: Config) -> None:
    first = parts[0]
    if first.content_type in ("pinned_message", "new_chat_members") or (first.text or "").startswith("/"):
        return
    if any(m.has_protected_content for m in parts):
        return await first.answer("Этот пост запрещено пересылать. Перешлите другой.")
    ids = [m.message_id for m in parts]
    title = next((title_of(m) for m in parts if m.text or m.caption), "Альбом" if len(parts) > 1 else title_of(first))
    data = await state.get_data()
    if await state.get_state() == P.replace.state and data.get("mailing"):
        m = await db.mailing(data["mailing"])
        await state.clear()
        if m and m["user_id"] == first.from_user.id:
            await db.replace_post(m["id"], title, ids)
            await first.answer("✅ Пост заменён")
            return await mailing_screen(first, db, config, m["id"])
    p = await db.partner(first.from_user.id)
    used = await db.count_mailings(first.from_user.id)
    if used >= p["slots"]:
        return await show(first, f"Все места заняты: {used} из {p['slots']}.\nУдалите ненужную рассылку.",
                          kb([[btn("📣 Мои рассылки", "p:home")]]))
    await state.update_data(draft={"ids": ids, "title": title})
    chat = db.get("group_title") or "наш чат"
    await show(first, f"📣 <b>Пост получен</b>\n\nЧат: {esc(chat)}\nКаждые {db.num('interval')} минут", kb([[
        btn("▶️ Запустить", "p:launch", "success"), btn("✖️ Отмена", "p:home")]]))
