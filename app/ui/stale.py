"""Unified stale-callback UX."""
from __future__ import annotations

from aiogram.types import InlineKeyboardButton, InlineKeyboardMarkup

STALE_TEXT_AR = "هذا الإجراء لم يعد متاحاً"


def stale_kb() -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(
        inline_keyboard=[
            [InlineKeyboardButton(text="↩️ القائمة", callback_data="shop:list")]
        ]
    )


async def answer_stale(callback) -> None:  # noqa: ANN001
    try:
        await callback.answer(STALE_TEXT_AR, show_alert=True)
    except Exception:
        pass
    try:
        await callback.message.answer(STALE_TEXT_AR, reply_markup=stale_kb())
    except Exception:
        pass
