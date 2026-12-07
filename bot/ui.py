"""Кнопки и экраны: одно сообщение, которое меняется на месте."""

from __future__ import annotations

from aiogram.exceptions import TelegramBadRequest
import asyncio

from aiogram.exceptions import TelegramRetryAfter
from aiogram.types import (CallbackQuery, InlineKeyboardButton, InlineKeyboardMarkup, KeyboardButton,
                           LinkPreviewOptions, Message, ReplyKeyboardMarkup)

NO_PREVIEW = LinkPreviewOptions(is_disabled=True)
MY_MAILINGS = "📣 Мои рассылки"
# постоянная кнопка внизу экрана у партнёра
PARTNER_KB = ReplyKeyboardMarkup(keyboard=[[KeyboardButton(text=MY_MAILINGS)]], resize_keyboard=True,
                                 is_persistent=True)


def btn(text: str, data: str | None = None, style: str | None = None, url: str | None = None) -> InlineKeyboardButton:
    """style: success зелёная, danger красная, primary синяя."""
    return InlineKeyboardButton(text=text, callback_data=None if url else data, url=url, style=style)


def kb(rows: list[list[InlineKeyboardButton]]) -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(inline_keyboard=[r for r in rows if r])


def pairs(buttons: list[InlineKeyboardButton]) -> list[list[InlineKeyboardButton]]:
    """По две кнопки в ряд: только для коротких подписей."""
    return [buttons[i:i + 2] for i in range(0, len(buttons), 2)]


def column(buttons: list[InlineKeyboardButton]) -> list[list[InlineKeyboardButton]]:
    """По одной кнопке в ряд: для длинных подписей, чтобы текст не обрезался."""
    return [[b] for b in buttons]


async def show(target: Message | CallbackQuery, text: str, markup: InlineKeyboardMarkup | None = None) -> None:
    try:
        await _show(target, text, markup)
    except TelegramRetryAfter as exc:          # Telegram просит подождать: ждём и показываем ещё раз
        await asyncio.sleep(exc.retry_after + 0.5)
        await _show(target, text, markup)


async def _show(target: Message | CallbackQuery, text: str, markup: InlineKeyboardMarkup | None) -> None:
    if isinstance(target, CallbackQuery):
        try:
            await target.answer()
        except TelegramBadRequest:
            pass
        try:
            await target.message.edit_text(text, parse_mode="HTML", reply_markup=markup, link_preview_options=NO_PREVIEW)
            return
        except TelegramBadRequest as exc:
            if "not modified" in str(exc):
                return
        await target.message.answer(text, parse_mode="HTML", reply_markup=markup, link_preview_options=NO_PREVIEW)
    else:
        await target.answer(text, parse_mode="HTML", reply_markup=markup, link_preview_options=NO_PREVIEW)


def esc(text: str) -> str:
    return (text or "").replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;")


def plural(n: int, one: str, few: str, many: str) -> str:
    if n % 10 == 1 and n % 100 != 11:
        return one
    if 2 <= n % 10 <= 4 and not 12 <= n % 100 <= 14:
        return few
    return many


def title_of(message: Message) -> str:
    text = (message.text or message.caption or "").strip()
    if text:
        line = text.splitlines()[0].strip()
        if len(line) > 30:
            line = line[:30].rsplit(" ", 1)[0] or line[:30]
        return line
    if message.photo:
        return "Фото"
    if message.video:
        return "Видео"
    if message.animation:
        return "GIF"
    return "Пост"
