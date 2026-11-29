from __future__ import annotations

import logging
import uuid
from typing import Any, Awaitable, Callable, Dict, Set

from aiogram import BaseMiddleware, Bot
from aiogram.types import CallbackQuery, Message, TelegramObject

from app.config import get_settings

logger = logging.getLogger(__name__)
_critical_sent: Set[str] = set()


class GlobalErrorMiddleware(BaseMiddleware):
    async def __call__(
        self,
        handler: Callable[[TelegramObject, Dict[str, Any]], Awaitable[Any]],
        event: TelegramObject,
        data: Dict[str, Any],
    ) -> Any:
        try:
            return await handler(event, data)
        except Exception:
            err_id = uuid.uuid4().hex[:8]
            logger.exception("Unhandled error id=%s", err_id)
            friendly = (
                f"حدث خطأ غير متوقع. رقم المرجع: <code>{err_id}</code>\n"
                "جرّب لاحقاً أو تواصل مع الدعم."
            )
            try:
                if isinstance(event, Message):
                    await event.answer(friendly, parse_mode="HTML")
                elif isinstance(event, CallbackQuery):
                    await event.answer("خطأ — تم تسجيله", show_alert=True)
                    if event.message:
                        await event.message.answer(friendly, parse_mode="HTML")
            except Exception:
                pass

            # Critical notify once per error-id prefix class
            key = f"critical:{err_id[:4]}"
            if key not in _critical_sent:
                _critical_sent.add(key)
                bot: Bot | None = data.get("bot")
                cfg = get_settings()
                if bot is not None:
                    for admin_id in cfg.admin_ids:
                        try:
                            await bot.send_message(
                                admin_id,
                                f"🚨 Critical error <code>{err_id}</code> — check logs.",
                                parse_mode="HTML",
                            )
                        except Exception:
                            pass
            return None
