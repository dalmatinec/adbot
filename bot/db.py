"""SQLite: партнёры, ключи, рассылки, запросы ключа, настройки.

Быстро и без лишних обращений к базе:
- настройки, список партнёров, их места и число рассылок держим в памяти, проверка доступа на каждое
  нажатие в базу не ходит;
- на всё, что ищется часто, есть индексы (очередь, рассылки партнёра, ключи);
- WAL и synchronous=NORMAL: запись не ждёт диска на каждом шаге и не блокирует чтение.
"""

from __future__ import annotations

import hashlib
import json
import secrets
import time

import aiosqlite

SCHEMA = """
CREATE TABLE IF NOT EXISTS partners (
    user_id   INTEGER PRIMARY KEY,
    name      TEXT NOT NULL DEFAULT '',
    username  TEXT NOT NULL DEFAULT '',
    slots     INTEGER NOT NULL DEFAULT 3,
    active    INTEGER NOT NULL DEFAULT 1,
    created   INTEGER NOT NULL
);
CREATE TABLE IF NOT EXISTS keys (
    hash      TEXT PRIMARY KEY,         -- сам ключ не храним, только хеш
    slots     INTEGER NOT NULL,
    created   INTEGER NOT NULL,
    expires   INTEGER NOT NULL,
    used_by   INTEGER
);
CREATE TABLE IF NOT EXISTS mailings (
    id        INTEGER PRIMARY KEY AUTOINCREMENT,
    user_id   INTEGER NOT NULL,
    title     TEXT NOT NULL,
    msg_ids   TEXT NOT NULL,            -- сообщения в чате партнёра с ботом (альбом = несколько)
    active    INTEGER NOT NULL DEFAULT 0,
    next_at   INTEGER NOT NULL DEFAULT 0,
    sent      INTEGER NOT NULL DEFAULT 0,
    last_ids  TEXT NOT NULL DEFAULT '[]', -- последняя отправка в группу, чтобы удалить её перед новой
    from_chat INTEGER NOT NULL DEFAULT 0, -- где лежит пост: канал-хранилище, 0 = чат партнёра с ботом
    created   INTEGER NOT NULL
);
CREATE INDEX IF NOT EXISTS mailings_due ON mailings(active, next_at);
CREATE INDEX IF NOT EXISTS mailings_user ON mailings(user_id, id);
CREATE INDEX IF NOT EXISTS keys_free ON keys(used_by, expires);
CREATE TABLE IF NOT EXISTS requests (
    user_id   INTEGER PRIMARY KEY,
    name      TEXT NOT NULL DEFAULT '',
    username  TEXT NOT NULL DEFAULT '',
    created   INTEGER NOT NULL
);
CREATE TABLE IF NOT EXISTS settings (
    key   TEXT PRIMARY KEY,
    value TEXT NOT NULL
);
"""

DEFAULTS = {
    "group_id": "",
    "group_title": "",
    "interval": "60",       # минут между отправками одной рассылки
    "gap": "20",            # секунд между любыми двумя рекламами в группе
    "quiet": "",            # тихие часы «1-8» (с 01:00 до 08:00) или пусто
    "delete_old": "1",      # удалять прошлую отправку рассылки перед новой
    "slots": "3",           # рассылок у нового партнёра
    "contact": "",          # @username для кнопки Связаться
    "storage_id": "",       # приватный канал-хранилище: посты и бэкапы, переживает замену бота
    "storage_title": "",
}

KEY_TTL = 7 * 86400         # неиспользованный ключ сгорает через неделю
KEY_ALPHABET = "ABCDEFGHJKLMNPQRSTUVWXYZ23456789"   # без похожих O/0 и I/1


def key_hash(key: str) -> str:
    return hashlib.sha256(key.strip().upper().encode()).hexdigest()


class Database:
    def __init__(self, path: str) -> None:
        self.path = path
        self.conn: aiosqlite.Connection | None = None
        self._settings: dict[str, str] = dict(DEFAULTS)
        self.partners: dict[int, bool] = {}       # user_id → активен
        self.slots: dict[int, int] = {}           # user_id → мест
        self._count: dict[int, int] = {}          # user_id → рассылок

    async def connect(self) -> None:
        self.conn = await aiosqlite.connect(self.path)
        self.conn.row_factory = aiosqlite.Row
        for pragma in ("journal_mode=WAL", "synchronous=NORMAL", "temp_store=MEMORY", "cache_size=-16000",
                       "busy_timeout=5000", "foreign_keys=ON"):
            await self.conn.execute(f"PRAGMA {pragma}")
        await self.conn.executescript(SCHEMA)
        try:   # база от прошлой версии
            await self.conn.execute("ALTER TABLE mailings ADD COLUMN from_chat INTEGER NOT NULL DEFAULT 0")
        except aiosqlite.OperationalError:
            pass
        await self.conn.commit()
        for row in await self._all("SELECT key, value FROM settings"):
            self._settings[row["key"]] = row["value"]
        for row in await self._all("SELECT user_id, active, slots FROM partners"):
            self.partners[row["user_id"]] = bool(row["active"])
            self.slots[row["user_id"]] = row["slots"]
        for row in await self._all("SELECT user_id, COUNT(*) n FROM mailings GROUP BY user_id"):
            self._count[row["user_id"]] = row["n"]
        await self.conn.execute("PRAGMA optimize")

    async def close(self) -> None:
        if self.conn:
            await self.conn.close()

    async def _one(self, sql: str, args: tuple = ()):
        async with self.conn.execute(sql, args) as cur:
            return await cur.fetchone()

    async def _all(self, sql: str, args: tuple = ()) -> list:
        async with self.conn.execute(sql, args) as cur:
            return list(await cur.fetchall())

    async def _run(self, sql: str, args: tuple = ()) -> int:
        cur = await self.conn.execute(sql, args)
        await self.conn.commit()
        return cur.lastrowid

    # ---------- настройки ----------

    def get(self, key: str) -> str:
        return self._settings.get(key, DEFAULTS.get(key, ""))

    def num(self, key: str) -> int:
        try:
            return int(self.get(key))
        except ValueError:
            return int(DEFAULTS[key] or 0)

    async def set(self, key: str, value: str) -> None:
        self._settings[key] = value
        await self._run("INSERT INTO settings(key, value) VALUES(?, ?) "
                        "ON CONFLICT(key) DO UPDATE SET value=excluded.value", (key, value))

    @property
    def group_id(self) -> int | None:
        v = self.get("group_id")
        return int(v) if v else None

    @property
    def storage_id(self) -> int | None:
        v = self.get("storage_id")
        return int(v) if v else None

    # ---------- партнёры ----------

    def is_partner(self, user_id: int) -> bool:
        return self.partners.get(user_id, False)

    async def add_partner(self, user_id: int, name: str, username: str, slots: int) -> None:
        await self._run("INSERT INTO partners(user_id, name, username, slots, created) VALUES(?, ?, ?, ?, ?) "
                        "ON CONFLICT(user_id) DO UPDATE SET active=1, name=excluded.name, "
                        "username=excluded.username, slots=MAX(slots, excluded.slots)",
                        (user_id, name, username, slots, int(time.time())))
        self.partners[user_id] = True
        self.slots[user_id] = max(self.slots.get(user_id, 0), slots)
        await self._run("DELETE FROM requests WHERE user_id=?", (user_id,))

    async def partner(self, user_id: int):
        return await self._one("SELECT * FROM partners WHERE user_id=?", (user_id,))

    async def partner_list(self) -> list:
        return await self._all(
            "SELECT p.*, (SELECT COUNT(*) FROM mailings m WHERE m.user_id=p.user_id) AS n, "
            "(SELECT COUNT(*) FROM mailings m WHERE m.user_id=p.user_id AND m.active=1) AS running "
            "FROM partners p ORDER BY p.active DESC, p.created DESC")

    async def set_partner_active(self, user_id: int, active: bool) -> None:
        await self._run("UPDATE partners SET active=? WHERE user_id=?", (int(active), user_id))
        if not active:
            await self._run("UPDATE mailings SET active=0 WHERE user_id=?", (user_id,))
        self.partners[user_id] = active

    async def set_slots(self, user_id: int, slots: int) -> None:
        slots = max(1, min(slots, 10))
        await self._run("UPDATE partners SET slots=? WHERE user_id=?", (slots, user_id))
        self.slots[user_id] = slots

    async def delete_partner(self, user_id: int) -> None:
        await self._run("DELETE FROM mailings WHERE user_id=?", (user_id,))
        await self._run("DELETE FROM partners WHERE user_id=?", (user_id,))
        self.partners.pop(user_id, None)
        self.slots.pop(user_id, None)
        self._count.pop(user_id, None)

    # ---------- ключи ----------

    async def new_key(self, slots: int) -> str:
        key = "".join(secrets.choice(KEY_ALPHABET) for _ in range(8))
        now = int(time.time())
        await self._run("INSERT INTO keys(hash, slots, created, expires) VALUES(?, ?, ?, ?)",
                        (key_hash(key), slots, now, now + KEY_TTL))
        return key

    async def use_key(self, key: str, user_id: int) -> int | None:
        """Число мест, если ключ подошёл. Ключ одноразовый."""
        row = await self._one("SELECT * FROM keys WHERE hash=? AND used_by IS NULL AND expires>?",
                              (key_hash(key), int(time.time())))
        if not row:
            return None
        await self._run("UPDATE keys SET used_by=? WHERE hash=?", (user_id, row["hash"]))
        return row["slots"]

    async def pending_keys(self) -> int:
        row = await self._one("SELECT COUNT(*) FROM keys WHERE used_by IS NULL AND expires>?", (int(time.time()),))
        return row[0]

    async def drop_unused_keys(self) -> None:
        await self._run("DELETE FROM keys WHERE used_by IS NULL")

    async def clean_keys(self) -> None:
        """Сгоревшие и давно использованные ключи больше не нужны."""
        now = int(time.time())
        await self._run("DELETE FROM keys WHERE (used_by IS NULL AND expires<?) OR (used_by IS NOT NULL AND created<?)",
                        (now, now - 30 * 86400))

    async def snapshot(self, path: str) -> None:
        """Целостная копия базы на ходу, без остановки бота."""
        await self.conn.execute("VACUUM INTO ?", (path,))

    # ---------- запросы ключа ----------

    async def add_request(self, user_id: int, name: str, username: str) -> bool:
        """False, если запрос уже есть."""
        if await self._one("SELECT 1 FROM requests WHERE user_id=?", (user_id,)):
            return False
        await self._run("INSERT INTO requests(user_id, name, username, created) VALUES(?, ?, ?, ?)",
                        (user_id, name, username, int(time.time())))
        return True

    async def request(self, user_id: int):
        return await self._one("SELECT * FROM requests WHERE user_id=?", (user_id,))

    async def drop_request(self, user_id: int) -> None:
        await self._run("DELETE FROM requests WHERE user_id=?", (user_id,))

    # ---------- рассылки ----------

    async def add_mailing(self, user_id: int, title: str, msg_ids: list[int], from_chat: int = 0) -> int:
        mailing_id = await self._run(
            "INSERT INTO mailings(user_id, title, msg_ids, from_chat, created) VALUES(?, ?, ?, ?, ?)",
            (user_id, title, json.dumps(msg_ids), from_chat, int(time.time())))
        self._count[user_id] = self._count.get(user_id, 0) + 1
        return mailing_id

    async def mailing(self, mailing_id: int):
        return await self._one("SELECT * FROM mailings WHERE id=?", (mailing_id,))

    async def mailings(self, user_id: int) -> list:
        return await self._all("SELECT * FROM mailings WHERE user_id=? ORDER BY id", (user_id,))

    async def count_mailings(self, user_id: int) -> int:
        return self._count.get(user_id, 0)

    async def set_running(self, mailing_id: int, running: bool) -> None:
        await self._run("UPDATE mailings SET active=?, next_at=CASE WHEN ? THEN ? ELSE next_at END WHERE id=?",
                        (int(running), int(running), int(time.time()), mailing_id))

    async def replace_post(self, mailing_id: int, title: str, msg_ids: list[int], from_chat: int = 0) -> None:
        await self._run("UPDATE mailings SET title=?, msg_ids=?, from_chat=? WHERE id=?",
                        (title, json.dumps(msg_ids), from_chat, mailing_id))

    async def move_post(self, mailing_id: int, msg_ids: list[int], from_chat: int) -> None:
        await self._run("UPDATE mailings SET msg_ids=?, from_chat=? WHERE id=?",
                        (json.dumps(msg_ids), from_chat, mailing_id))

    async def not_in_storage(self, storage_id: int) -> list:
        return await self._all("SELECT * FROM mailings WHERE from_chat!=?", (storage_id,))

    async def delete_mailing(self, mailing_id: int) -> None:
        row = await self._one("SELECT user_id FROM mailings WHERE id=?", (mailing_id,))
        await self._run("DELETE FROM mailings WHERE id=?", (mailing_id,))
        if row:
            self._count[row[0]] = max(0, self._count.get(row[0], 1) - 1)

    async def next_due_at(self) -> int | None:
        """Когда подойдёт ближайшая рассылка: очередь спит до этого момента, а не дёргает базу."""
        row = await self._one("SELECT MIN(m.next_at) FROM mailings m JOIN partners p ON p.user_id=m.user_id "
                              "WHERE m.active=1 AND p.active=1")
        return row[0] if row else None

    async def due(self, now: int):
        """Рассылка, чья очередь подошла раньше всех."""
        return await self._one(
            "SELECT m.* FROM mailings m JOIN partners p ON p.user_id=m.user_id "
            "WHERE m.active=1 AND p.active=1 AND m.next_at<=? ORDER BY m.next_at, m.id LIMIT 1", (now,))

    async def queue(self) -> list:
        return await self._all(
            "SELECT m.*, p.name, p.username FROM mailings m JOIN partners p ON p.user_id=m.user_id "
            "WHERE m.active=1 AND p.active=1 ORDER BY m.next_at, m.id")

    async def mark_sent(self, mailing_id: int, last_ids: list[int], next_at: int) -> None:
        await self._run("UPDATE mailings SET sent=sent+1, last_ids=?, next_at=? WHERE id=?",
                        (json.dumps(last_ids), next_at, mailing_id))

    async def stats(self) -> dict[str, int]:
        p = await self._one("SELECT COUNT(*), COALESCE(SUM(active), 0) FROM partners")
        m = await self._one("SELECT COUNT(*), COALESCE(SUM(active), 0) FROM mailings")
        r = await self._one("SELECT COUNT(*) FROM requests")
        return {"partners": p[0], "partners_on": p[1], "mailings": m[0], "running": m[1], "requests": r[0]}
