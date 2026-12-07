"""Проверка без Telegram: фейковая сессия записывает запросы и отвечает правдоподобно."""

from __future__ import annotations

import datetime as dt
import itertools
import time
from zoneinfo import ZoneInfo

import pytest
from aiogram import Bot
from aiogram.client.session.base import BaseSession
from aiogram.exceptions import TelegramBadRequest
from aiogram.methods import ForwardMessages
from aiogram.types import Chat, Message, MessageId, User

from bot.__main__ import build_dispatcher
from bot.config import Config
from bot.db import Database
from bot import antispam, backup
from bot.handlers import guest
from bot.scheduler import Scheduler, in_quiet

OWNER, PARTNER, STRANGER = 100, 300, 400
GROUP = -1001
BOT_ID = 999
TZ = ZoneInfo("Asia/Almaty")


class FakeSession(BaseSession):
    def __init__(self) -> None:
        super().__init__()
        self.calls: list = []
        self.ids = itertools.count(5000)
        self.fail: dict[str, list[Exception]] = {}
        self.bot_admin = True
        self.documents: list = []
        self.chats = {-1002: (-1002, "supergroup", "Новый чат"), "@newchat": (-1002, "supergroup", "Новый чат"),
                      -1003: (-1003, "channel", "Хранилище"), -1004: (-1004, "group", "Обычная группа")}

    async def close(self) -> None:
        pass

    async def stream_content(self, *a, **k):
        yield b""

    async def make_request(self, bot, method, timeout=None):
        name = type(method).__name__
        if self.fail.get(name):
            raise self.fail[name].pop(0)
        self.calls.append((name, method))
        if name == "GetMe":
            return User(id=BOT_ID, is_bot=True, first_name="Ad", username="ad_bot")
        if name == "GetChatMember":
            from aiogram.types import ChatMemberAdministrator, ChatMemberMember
            uu = User(id=method.user_id, is_bot=method.user_id == BOT_ID, first_name="x")
            if method.user_id == BOT_ID and self.bot_admin:
                flags = {k: False for k in ChatMemberAdministrator.model_fields
                         if k.startswith("can_") and k != "can_be_edited"
                         and ChatMemberAdministrator.model_fields[k].is_required()}
                flags["can_delete_messages"] = True
                flags["can_post_messages"] = True
                return ChatMemberAdministrator(user=uu, can_be_edited=False, is_anonymous=False, **flags)
            return ChatMemberMember(user=uu)
        if name == "GetChat":
            from aiogram.types import ChatFullInfo
            if method.chat_id in self.chats:
                cid, ctype, title = self.chats[method.chat_id]
                return ChatFullInfo.model_construct(id=cid, type=ctype, title=title)
            raise TelegramBadRequest(method=method, message="Bad Request: chat not found")
        if method.__returning__ is bool:
            return True
        if name == "SendDocument":
            self.documents.append(method)
        if isinstance(method, ForwardMessages):
            return [MessageId(message_id=next(self.ids)) for _ in method.message_ids]
        chat_id = getattr(method, "chat_id", 0) or 0
        return Message(message_id=next(self.ids), date=dt.datetime.now(),
                       chat=Chat(id=chat_id, type="private" if chat_id > 0 else "supergroup"))

    def of(self, name: str) -> list:
        return [m for n, m in self.calls if n == name]


def u(uid: int) -> dict:
    return {"id": uid, "is_bot": False, "first_name": f"U{uid}", "username": f"user{uid}"}


_mid = itertools.count(1)


def msg(chat_id: int, from_id: int, text: str | None = None, **extra) -> dict:
    chat = ({"id": chat_id, "type": "private", "first_name": "x"} if chat_id > 0
            else {"id": chat_id, "type": "supergroup", "title": "Cruise"})
    m = {"message_id": next(_mid), "date": 1700000000, "chat": chat, "from": u(from_id)}
    if text is not None:
        m["text"] = text
        if text.startswith("/"):
            m["entities"] = [{"type": "bot_command", "offset": 0, "length": len(text.split()[0])}]
    m.update(extra)
    return m


class Env:
    def __init__(self, dp, bot, session, db):
        self.dp, self.bot, self.s, self.db = dp, bot, session, db
        self.sched = Scheduler(bot, db, TZ, frozenset({OWNER}))

    async def send(self, message: dict) -> dict:
        await self.dp.feed_raw_update(self.bot, {"update_id": next(_mid), "message": message})
        return message

    async def click(self, from_id: int, data: str) -> None:
        await self.dp.feed_raw_update(self.bot, {"update_id": next(_mid), "callback_query": {
            "id": str(next(_mid)), "from": u(from_id), "chat_instance": "1", "data": data,
            "message": {"message_id": next(_mid), "date": 1700000000, "text": "x",
                        "chat": {"id": from_id, "type": "private", "first_name": "x"}}}})

    def last_text(self, chat_id: int) -> str:
        texts = [m.text for n, m in self.s.calls if n in ("SendMessage", "EditMessageText")
                 and getattr(m, "chat_id", chat_id) in (chat_id, None)]
        return texts[-1]

    def last_kb(self) -> list:
        m = [m for n, m in self.s.calls if n in ("SendMessage", "EditMessageText") and m.reply_markup][-1]
        return m.reply_markup.inline_keyboard


_dp = None


@pytest.fixture
async def env(tmp_path):
    global _dp
    guest._wrong.clear()
    guest._answered.clear()
    antispam.CLICK_GAP, antispam.MSG_LIMIT = 0, 1000      # в тестах жмём быстрее любого человека
    db = Database(str(tmp_path / "t.db"))
    await db.connect()
    config = Config(bot_token=f"{BOT_ID}:x", owner_ids=frozenset({OWNER}), db_path="", tz=TZ, proxy=None)
    if _dp is None:
        _dp = build_dispatcher(config, db)
    _dp["db"] = db
    _dp["antispam"].clicks.clear()
    _dp["antispam"].msgs.clear()
    _dp["antispam"].muted.clear()
    session = FakeSession()
    bot = Bot(f"{BOT_ID}:x", session=session)
    yield Env(_dp, bot, session, db)
    await db.close()


async def setup_group(env: Env) -> None:
    await env.send(msg(GROUP, OWNER, "/setgroup"))
    assert env.db.group_id == GROUP


async def make_partner(env: Env, uid: int = PARTNER) -> None:
    key = await env.db.new_key(3)
    await env.send(msg(uid, uid, f"/start {key}"))
    assert env.db.is_partner(uid)


async def create_mailing(env: Env, uid: int = PARTNER, text: str = "Скидка 20% до воскресенья") -> int:
    await env.send(msg(uid, uid, text, forward_origin={"type": "channel", "date": 1700000000, "message_id": 5,
                                                     "chat": {"id": -100777, "type": "channel", "title": "Shop"}}))
    await env.click(uid, "p:launch")
    return (await env.db.mailings(uid))[-1]["id"]


def max_two_per_row(rows: list) -> bool:
    return all(len(r) <= 2 for r in rows)


# ---------- вход ----------

async def test_stranger_start_asks_for_key(env):
    await setup_group(env)
    await env.db.set("contact", "boss")
    await env.send(msg(STRANGER, STRANGER, "/start"))
    text = env.last_text(STRANGER)
    assert "Бот для рекламы в чате <b>Cruise</b>" in text and "Отправьте ключ доступа" in text
    kb = env.last_kb()
    assert kb[0][0].callback_data == "g:req" and kb[1][0].url == "https://t.me/boss"
    for bad in ("—", "«", "»"):
        assert bad not in text


async def test_key_by_text_one_time_and_bruteforce(env):
    key = await env.db.new_key(2)
    await env.send(msg(PARTNER, PARTNER, key.lower()))
    assert env.db.is_partner(PARTNER)
    assert (await env.db.partner(PARTNER))["slots"] == 2
    await env.send(msg(STRANGER, STRANGER, key))                 # одноразовый
    assert not env.db.is_partner(STRANGER) and "не подошёл" in env.last_text(STRANGER)
    for _ in range(6):
        await env.send(msg(STRANGER, STRANGER, "WRONGKEY"))
    answers = [m for m in env.s.of("SendMessage") if m.chat_id == STRANGER and "не подошёл" in m.text]
    assert len(answers) == 5                                     # после пятой попытки бот молчит


async def test_request_key_and_owner_gives(env):
    await env.click(STRANGER, "g:req")
    note = [m for m in env.s.of("SendMessage") if m.chat_id == OWNER][-1]
    assert "Запрос ключа" in note.text
    assert note.reply_markup.inline_keyboard[0][0].style == "success"
    assert all(len(r) == 1 for r in note.reply_markup.inline_keyboard)
    await env.click(STRANGER, "g:req")
    assert "уже отправлен" in env.s.of("AnswerCallbackQuery")[-1].text
    await env.click(OWNER, f"o:give:{STRANGER}")
    assert env.db.is_partner(STRANGER)
    assert any(m.chat_id == STRANGER and "Доступ открыт" in m.text for m in env.s.of("SendMessage"))


# ---------- кабинет ----------

async def test_partner_flow(env):
    await setup_group(env)
    await make_partner(env)
    assert "Реклама в чате Cruise" in env.last_text(PARTNER)
    menu = env.last_kb()
    assert menu[0][0].text == "➕ Создать рассылку" and menu[0][0].style == "success"
    assert menu[1][0].text == "📣 Мои рассылки"
    accepted = [m for m in env.s.of("SendMessage") if m.chat_id == PARTNER and m.text == "✅ Ключ принят"][-1]
    assert accepted.reply_markup.keyboard[0][0].text == "📣 Мои рассылки"
    await env.send(msg(PARTNER, PARTNER, "Скидка 20% до воскресенья. Доставка за час"))
    assert "Пост получен" in env.last_text(PARTNER)
    kb = env.last_kb()
    assert kb[0][0].text == "▶️ Запустить" and kb[0][0].style == "success"
    await env.click(PARTNER, "p:launch")
    m = (await env.db.mailings(PARTNER))[0]
    assert m["active"] and m["title"] == "Скидка 20% до воскресенья."
    kb = env.last_kb()
    assert kb[0][0].text == "⏸ Остановить" and kb[0][0].style == "danger" and max_two_per_row(kb)
    await env.click(PARTNER, f"p:stop:{m['id']}")
    assert not (await env.db.mailing(m["id"]))["active"]
    assert env.last_kb()[0][0].style == "success"
    await env.click(PARTNER, f"p:rep:{m['id']}")
    await env.send(msg(PARTNER, PARTNER, "Новый пост"))
    assert (await env.db.mailing(m["id"]))["title"] == "Новый пост"
    await env.click(PARTNER, f"p:delok:{m['id']}")
    assert await env.db.mailings(PARTNER) == []


async def test_slots_limit(env):
    await make_partner(env)
    await env.db.set_slots(PARTNER, 1)
    await create_mailing(env)
    await env.send(msg(PARTNER, PARTNER, "Второй пост"))
    assert "Все места заняты" in env.last_text(PARTNER)


async def test_other_partner_cannot_touch_mailing(env):
    await make_partner(env)
    mid = await create_mailing(env)
    await make_partner(env, STRANGER)
    await env.click(STRANGER, f"p:delok:{mid}")
    assert await env.db.mailing(mid) is not None


# ---------- очередь ----------

async def test_scheduler_sends_and_respects_gap(env):
    await setup_group(env)
    await make_partner(env)
    mid = await create_mailing(env)
    now = time.time()
    await env.sched.tick(now)
    fwd = env.s.of("ForwardMessages")
    assert len(fwd) == 1 and fwd[0].chat_id == GROUP and fwd[0].from_chat_id == PARTNER
    row = await env.db.mailing(mid)
    assert row["sent"] == 1 and row["next_at"] >= int(now) + 60 * 60 - 1
    await env.db._run("UPDATE mailings SET next_at=0 WHERE id=?", (mid,))
    await env.sched.tick(time.time())                          # пауза между рекламами ещё не прошла
    assert len(env.s.of("ForwardMessages")) == 1
    env.sched.last_send = 0
    await env.sched.tick(time.time())
    assert len(env.s.of("ForwardMessages")) == 2
    assert not env.s.of("DeleteMessages")                      # старую рекламу не удаляем


async def test_scheduler_pauses_when_post_deleted(env):
    await setup_group(env)
    await make_partner(env)
    mid = await create_mailing(env)
    env.s.fail["ForwardMessages"] = [TelegramBadRequest(method=None, message="Bad Request: message to forward not found")]
    await env.sched.tick(time.time())
    assert not (await env.db.mailing(mid))["active"]
    assert "Рассылка остановлена" in [m for m in env.s.of("SendMessage") if m.chat_id == PARTNER][-1].text


def test_quiet_hours():
    night = dt.datetime(2026, 12, 7, 3, 0, tzinfo=TZ).timestamp()
    day = dt.datetime(2026, 12, 7, 12, 0, tzinfo=TZ).timestamp()
    late = dt.datetime(2026, 12, 7, 23, 30, tzinfo=TZ).timestamp()
    assert in_quiet("1-8", TZ, night) and not in_quiet("1-8", TZ, day)
    assert in_quiet("23-8", TZ, late) and in_quiet("23-8", TZ, night) and not in_quiet("23-8", TZ, day)
    assert not in_quiet("", TZ, night)


async def test_disabled_partner_stops(env):
    await setup_group(env)
    await make_partner(env)
    mid = await create_mailing(env)
    await env.click(OWNER, f"o:poff:{PARTNER}")
    assert not (await env.db.mailing(mid))["active"]
    await env.send(msg(PARTNER, PARTNER, "/start"))
    assert "Доступ закрыт" in env.last_text(PARTNER)


# ---------- панель ----------

async def test_admin_panel_and_key(env):
    await env.send(msg(OWNER, OWNER, "/admin"))
    assert "Панель" in env.last_text(OWNER) and max_two_per_row(env.last_kb())
    await env.click(OWNER, "o:key")
    text = env.last_text(OWNER)
    assert "https://t.me/ad_bot?start=" in text
    await env.click(OWNER, "o:s:interval")                     # открывает варианты, ничего не меняет
    assert env.db.num("interval") == 60
    labels = [b.text for row in env.last_kb() for b in row]
    assert labels == ["30 мин", "✅ 60 мин", "90 мин", "2 часа", "4 часа", "⬅️ Назад"]
    assert max_two_per_row(env.last_kb())
    await env.click(OWNER, "o:v:interval:90")
    assert env.db.num("interval") == 90
    await env.click(OWNER, "o:v:quiet:0-8")
    assert env.db.get("quiet") == "0-8"
    await env.click(OWNER, "o:v:interval:7")                   # подделанное значение не принимаем
    assert env.db.num("interval") == 90
    await env.click(PARTNER, "o:v:interval:30")                # не владелец
    assert env.db.num("interval") == 90


async def test_my_mailings_button(env):
    await setup_group(env)
    await make_partner(env)
    await create_mailing(env)
    await env.send(msg(PARTNER, PARTNER, "/start"))
    text = env.last_text(PARTNER)
    assert "Мест: 1 из 3, свободно 2" in text and "Каждые 60 минут" in text
    assert "Скидка" not in text                                    # в главном меню рассылок нет
    assert env.last_kb()[1][0].text == "📣 Мои рассылки 1"
    await env.send(msg(PARTNER, PARTNER, "📣 Мои рассылки"))
    text = env.last_text(PARTNER)
    assert "Мои рассылки</b> 1 из 3" in text
    assert "🟢 Скидка 20% до воскресенья" in text and "следующая" in text
    assert env.last_kb()[-1][0].callback_data == "p:home"
    assert len(await env.db.mailings(PARTNER)) == 1                # кнопка не создала рассылку
    assert max_two_per_row(env.last_kb())


async def test_counts_cached_and_correct(env):
    await make_partner(env)
    a = await create_mailing(env)
    await create_mailing(env, text="Второй")
    assert await env.db.count_mailings(PARTNER) == 2
    await env.click(PARTNER, f"p:delok:{a}")
    assert await env.db.count_mailings(PARTNER) == 1
    async with env.db.conn.execute("EXPLAIN QUERY PLAN SELECT * FROM mailings WHERE user_id=? ORDER BY id",
                                   (PARTNER,)) as cur:
        plan = " ".join(str(tuple(r)) for r in await cur.fetchall())
    assert "mailings_user" in plan                                  # запрос идёт по индексу


async def test_set_chat_by_id_in_panel(env):
    await env.click(OWNER, "o:chat")
    assert "Отправьте сюда ID чата" in env.last_text(OWNER)
    await env.send(msg(OWNER, OWNER, "-1009999"))
    assert "не видит этот чат" in env.last_text(OWNER) and env.db.group_id is None
    await env.send(msg(OWNER, OWNER, "-1002"))
    assert env.db.group_id == -1002 and env.db.get("group_title") == "Новый чат"
    assert "✅ Чат подключён" in env.last_text(OWNER)
    await env.click(OWNER, "o:menu")
    await env.click(OWNER, "o:chat")
    env.s.bot_admin = False
    await env.send(msg(OWNER, OWNER, "@newchat"))
    assert "Сделайте бота админом" in env.last_text(OWNER)


# ---------- хранилище, бэкап, антиспам, сторож ----------

STORAGE = -1003


async def test_storage_keeps_posts_and_migrates(env):
    await setup_group(env)
    await make_partner(env)
    old = await create_mailing(env)                               # до хранилища: пост в чате партнёра
    assert (await env.db.mailing(old))["from_chat"] == 0
    await env.click(OWNER, "o:storage")
    await env.send(msg(OWNER, OWNER, "-1004"))
    assert "Нужен канал" in env.last_text(OWNER)
    await env.send(msg(OWNER, OWNER, str(STORAGE)))
    assert env.db.storage_id == STORAGE and "Перенесено постов: 1" in env.last_text(OWNER)
    assert (await env.db.mailing(old))["from_chat"] == STORAGE    # старую рассылку перенесли
    new = await create_mailing(env, text="Второй пост")
    to_storage = env.s.of("ForwardMessages")[-1]
    assert to_storage.chat_id == STORAGE and to_storage.from_chat_id == PARTNER and to_storage.disable_notification
    row = await env.db.mailing(new)
    assert row["from_chat"] == STORAGE
    await env.db._run("UPDATE mailings SET next_at=0, active=0 WHERE id=?", (old,))
    await env.sched.tick(time.time())
    to_group = env.s.of("ForwardMessages")[-1]
    assert to_group.chat_id == GROUP and to_group.from_chat_id == STORAGE   # в чат идёт из хранилища


async def test_backup_goes_only_to_storage(env, tmp_path):
    config = env.dp["config"]
    assert await backup.make_backup(env.bot, env.db, config) is False       # без хранилища не шлём
    await env.db.set("storage_id", str(STORAGE))
    from dataclasses import replace
    cfg = replace(config, db_path=str(tmp_path / "ads.db"))
    assert await backup.make_backup(env.bot, env.db, cfg) is True
    doc = env.s.documents[-1]
    assert doc.chat_id == STORAGE and doc.disable_notification
    import gzip
    raw = gzip.decompress(doc.document.data)
    assert raw.startswith(b"SQLite format 3")
    assert not [m for m in env.s.of("SendMessage") if m.chat_id == OWNER]  # в личку ничего


async def test_antispam_ignores_fast_clicks(env):
    await make_partner(env)
    antispam.CLICK_GAP = 0.7
    n = len(env.s.of("EditMessageText")) + len(env.s.of("SendMessage"))
    await env.click(PARTNER, "p:list")
    await env.click(PARTNER, "p:list")
    await env.click(PARTNER, "p:list")
    shown = len(env.s.of("EditMessageText")) + len(env.s.of("SendMessage")) - n
    assert shown == 1


def test_watchdog_notify(tmp_path, monkeypatch):
    import socket as so
    from bot import watchdog
    path = str(tmp_path / "notify.sock")
    srv = so.socket(so.AF_UNIX, so.SOCK_DGRAM)
    srv.bind(path)
    monkeypatch.setenv("NOTIFY_SOCKET", path)
    watchdog.notify("WATCHDOG=1")
    assert srv.recv(64) == b"WATCHDOG=1"
    srv.close()


async def test_admin_command_only_for_owners(env):
    from bot import commands
    commands._done.clear()
    await env.send(msg(OWNER, OWNER, "/start"))
    scopes = [m.scope for m in env.s.of("SetMyCommands")]
    assert any(getattr(sc, "chat_id", None) == OWNER for sc in scopes)
    n = len(env.s.of("SetMyCommands"))
    await env.send(msg(STRANGER, STRANGER, "/admin"))
    assert len(env.s.of("SetMyCommands")) == n                     # постороннему меню не меняем
    assert "Панель" not in env.last_text(STRANGER)
    await env.send(msg(STRANGER, STRANGER, "/start"))
    assert "/admin" not in env.last_text(STRANGER)
