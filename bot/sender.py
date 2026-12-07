"""Отправка с учётом лимитов Telegram.

В одну группу бот может писать примерно 20 сообщений в минуту. Когда лимит выбран, Telegram отвечает
Too Many Requests, retry after N. Ждём N секунд и повторяем. Все отправки в группу идут по очереди
через один замок, поэтому порядок сообщений сохраняется и ничего не теряется.
"""

from __future__ import annotations

import asyncio
import logging
from typing import Awaitable, Callable, TypeVar

from aiogram.exceptions import TelegramRetryAfter

log = logging.getLogger(__name__)
T = TypeVar("T")

_group_lock = asyncio.Lock()


async def retry(call: Callable[[], Awaitable[T]], tries: int = 6) -> T:
    for attempt in range(tries):
        try:
            return await call()
        except TelegramRetryAfter as exc:
            if attempt == tries - 1:
                raise
            log.info("антифлуд Telegram: жду %s сек", exc.retry_after)
            await asyncio.sleep(exc.retry_after + 0.5)
    raise RuntimeError("unreachable")


async def to_group(call: Callable[[], Awaitable[T]]) -> T:
    """Всё, что бот пишет в рабочую группу, идёт строго по одному."""
    async with _group_lock:
        return await retry(call)


def utf16_len(text: str) -> int:
    return len(text.encode("utf-16-le")) // 2
