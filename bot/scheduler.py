"""Очередь рекламы в группу.

Раз в несколько секунд берём рассылку, чья очередь подошла раньше всех, и пересылаем её пост в группу.
Между любыми двумя рекламами выдерживаем паузу (gap), ночью в тихие часы не шлём, на «подождите»
от Telegram ждём сколько скажут. Прошлую отправку рассылки удаляем, чтобы в чате висела только свежая.
"""

from __future__ import annotations

import asyncio
import contextlib
import json
import logging
import time
from datetime import datetime
from zoneinfo import ZoneInfo

from aiogram import Bot
from aiogram.exceptions import TelegramBadRequest, TelegramForbiddenError, TelegramRetryAfter

from bot.db import Database

log = logging.getLogger(__name__)

# ошибки, в которых виноват пост партнёра, а не группа
PARTNER_GONE = ("message to forward not found", "message_id_invalid", "no messages to forward",
                "message can't be forwarded", "blocked by the user", "user is deactivated", "protected")


def in_quiet(quiet: str, tz: ZoneInfo, now: float | None = None) -> bool:
    """quiet = «1-8»: с 01:00 до 08:00. Переход через полночь тоже работает: «23-7»."""
    if not quiet or "-" not in quiet:
        return False
    start, end = (int(x) for x in quiet.split("-", 1))
    hour = datetime.fromtimestamp(now or time.time(), tz).hour
    return start <= hour < end if start < end else (hour >= start or hour < end)


class Scheduler:
    def __init__(self, bot: Bot, db: Database, tz: ZoneInfo, owners: frozenset[int]) -> None:
        self.bot = bot
        self.db = db
        self.tz = tz
        self.owners = owners
        self.last_send = 0.0
        self.last_tick = time.time()          # для сторожа: очередь жива
        self.group_problem_reported = False
        self.task: asyncio.Task | None = None

    def start(self) -> None:
        self.task = asyncio.create_task(self.run())

    async def run(self) -> None:
        while True:
            self.last_tick = time.time()
            try:
                wait = await self.tick()
            except Exception:
                log.exception("ошибка в очереди рекламы")
                wait = 10
            # долгое ожидание режем на куски, чтобы сторож видел, что очередь жива
            end = time.time() + wait
            while (left := end - time.time()) > 0:
                await asyncio.sleep(min(left, 30))
                self.last_tick = time.time()

    async def tick(self, now: float | None = None) -> float:
        """Отправляет не больше одной рекламы. Возвращает, сколько секунд подождать до следующей проверки."""
        now = now or time.time()
        group = self.db.group_id
        if group is None:
            return 15
        if in_quiet(self.db.get("quiet"), self.tz, now):
            return 30
        gap = self.db.num("gap") - (now - self.last_send)
        if gap > 0:
            return min(gap, 5)
        row = await self.db.due(int(now))
        if row is None:
            nxt = await self.db.next_due_at()
            # ничего не подошло: спим до ближайшей рассылки, но не дольше 5 секунд (вдруг кто-то нажмёт Запустить)
            return 5 if nxt is None else max(1, min(nxt - now, 5))
        msg_ids = json.loads(row["msg_ids"])
        try:
            sent = await self.bot.forward_messages(group, row["from_chat"] or row["user_id"], msg_ids)
        except TelegramRetryAfter as exc:
            return exc.retry_after + 1
        except (TelegramBadRequest, TelegramForbiddenError) as exc:
            return await self._failed(row, str(exc).lower())
        self.last_send = time.time()
        self.group_problem_reported = False
        new_ids = [m.message_id for m in sent]
        if self.db.num("delete_old"):
            old = json.loads(row["last_ids"])
            if old:
                with contextlib.suppress(TelegramBadRequest, TelegramForbiddenError):
                    await self.bot.delete_messages(group, old)
        await self.db.mark_sent(row["id"], new_ids, int(now) + self.db.num("interval") * 60)
        return 1

    async def _partner_fault(self, error: str) -> bool:
        if any(p in error for p in PARTNER_GONE):
            return True
        if "chat not found" in error:          # чей чат пропал: проверим, жива ли группа
            try:
                await self.bot.get_chat(self.db.group_id)
                return True
            except (TelegramBadRequest, TelegramForbiddenError):
                return False
        return False

    async def _failed(self, row, error: str) -> float:
        if await self._partner_fault(error):
            # пост удалён из чата с ботом или партнёр заблокировал бота: ставим рассылку на паузу
            await self.db.set_running(row["id"], False)
            log.info("рассылка %s на паузе: %s", row["id"], error)
            with contextlib.suppress(Exception):
                await self.bot.send_message(
                    row["user_id"], f"⏸ Рассылка остановлена: {row['title']}\n\n"
                                    "Пост не найден. Откройте рассылку и замените пост.")
            return 1
        # беда с группой: бота удалили или лишили прав. Сообщаем владельцам один раз
        log.warning("не могу отправить в группу: %s", error)
        if not self.group_problem_reported:
            self.group_problem_reported = True
            for owner in self.owners:
                with contextlib.suppress(Exception):
                    await self.bot.send_message(owner, f"⚠️ Не получается отправить рекламу в чат.\n\n{error}\n\n"
                                                       "Проверьте, что бот есть в чате и может писать.")
        return 60
