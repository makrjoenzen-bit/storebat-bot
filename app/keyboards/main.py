from __future__ import annotations

from aiogram.types import KeyboardButton, ReplyKeyboardMarkup

from app.i18n import t


def main_menu_kb(lang: str = "ar") -> ReplyKeyboardMarkup:
    lang = (lang or "ar").lower()
    rows = [
        [
            KeyboardButton(text=t(lang, "menu_shop")),
            KeyboardButton(text=t(lang, "menu_orders")),
        ],
        [
            KeyboardButton(text=t(lang, "menu_referrals")),
            KeyboardButton(text=t(lang, "menu_lang")),
        ],
        [KeyboardButton(text=t(lang, "menu_support"))],
    ]
    return ReplyKeyboardMarkup(keyboard=rows, resize_keyboard=True)
