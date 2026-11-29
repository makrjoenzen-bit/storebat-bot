from __future__ import annotations

from aiogram.types import CopyTextButton, InlineKeyboardButton, InlineKeyboardMarkup

from app.models import Order
from app.security.html_safe import h
from app.ui.icons import icon_html


def format_delivery_message(order: Order, credentials: list[str]) -> str:
    body = h("\n".join(credentials))
    name = h(order.product.name if order.product else "Product")
    return (
        f"{icon_html('ok')} <b>تم تسليم الطلب #{int(order.id)}</b>\n"
        f"📦 {name} × {int(order.quantity)}\n\n"
        f"<blockquote><code>{body}</code></blockquote>\n"
        f"تم التسليم — شكراً لشرائك!"
    )


def delivery_copy_kb(credentials: list[str]) -> InlineKeyboardMarkup:
    rows: list[list[InlineKeyboardButton]] = []
    for line in credentials[:12]:
        preview = line if len(line) <= 28 else line[:25] + "…"
        rows.append(
            [
                InlineKeyboardButton(
                    text=f"📋 {preview}",
                    copy_text=CopyTextButton(text=line),
                )
            ]
        )
    return InlineKeyboardMarkup(inline_keyboard=rows or [[]])
