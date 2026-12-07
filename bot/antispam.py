"""Антиспам: если долбить кнопки или слать сообщения пачками, бот просто не реагирует.

- Кнопки: не чаще одного нажатия в 0,7 секунды от человека. Лишние нажатия гасим без ответа.
- Сообщения в личке: больше 20 за 10 секунд (альбом до 10 фото проходит) — минута тишины.
Владельцев не ограничиваем.
"""

from __future__ import annotations

import time
from collections import deque
from typing import Any, Awaitable, Callable

from aiogram import BaseMiddleware
from aiogram.types import CallbackQuery, Message, TelegramObject

CLICK_GAP = 0.7
MSG_WINDOW, MSG_LIMIT, MUTE = 10, 20, 60


class AntiSpam(BaseMiddleware):
    def __init__(self, owners: frozenset[int]) -> None:
        self.owners = owners
        self.clicks: dict[int, float] = {}
        self.msgs: dict[int, deque] = {}
        self.muted: dict[int, float] = {}
        self.cleaned = time.time()

    async def __call__(self, handler: Callable[[TelegramObject, dict[str, Any]], Awaitable[Any]],
                       event: TelegramObject, data: dict[str, Any]) -> Any:
        user = getattr(event, "from_user", None)
        if user is None or user.id in self.owners:
            return await handler(event, data)
        now = time.time()
        self._cleanup(now)
        if isinstance(event, CallbackQuery):
            if now - self.clicks.get(user.id, 0) < CLICK_GAP:
                try:
                    await event.answer()
                except Exception:
                    pass
                return None
            self.clicks[user.id] = now
        elif isinstance(event, Message) and event.chat.type == "private":
            if now < self.muted.get(user.id, 0):
                return None
            q = self.msgs.setdefault(user.id, deque())
            q.append(now)
            while q and now - q[0] > MSG_WINDOW:
                q.popleft()
            if len(q) > MSG_LIMIT:
                self.muted[user.id] = now + MUTE
                return None
        return await handler(event, data)

    def _cleanup(self, now: float) -> None:
        """Раз в 10 минут забываем тех, кто давно ничего не делал: память не растёт."""
        if now - self.cleaned < 600:
            return
        self.cleaned = now
        self.clicks = {k: v for k, v in self.clicks.items() if now - v < 60}
        self.muted = {k: v for k, v in self.muted.items() if v > now}
        self.msgs = {k: q for k, q in self.msgs.items() if q and now - q[-1] < MSG_WINDOW}
