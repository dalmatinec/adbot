"""Сторож для systemd: бот сообщает «я жив», пока очередь рекламы крутится.

Если бот завис (очередь не делала шаг 5 минут или встал весь процесс), сигнала нет,
и через 2 минуты (WatchdogSec в файле сервиса) systemd перезапускает бота.
Без systemd (например, при запуске руками) ничего не делает.
"""

from __future__ import annotations

import asyncio
import os
import socket
import time


def notify(state: str) -> None:
    addr = os.environ.get("NOTIFY_SOCKET")
    if not addr:
        return
    if addr.startswith("@"):
        addr = "\0" + addr[1:]
    try:
        with socket.socket(socket.AF_UNIX, socket.SOCK_DGRAM) as s:
            s.connect(addr)
            s.sendall(state.encode())
    except OSError:
        pass


async def heartbeat(scheduler) -> None:
    while True:
        # пока ждём связь с Telegram, очередь ещё не запущена: это не зависание
        if scheduler.task is None or time.time() - scheduler.last_tick < 300:
            notify("WATCHDOG=1")
        await asyncio.sleep(30)
