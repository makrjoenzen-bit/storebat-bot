from __future__ import annotations

import logging
from typing import Any, Awaitable, Callable, Dict

from aiogram import BaseMiddleware, Bot
from aiogram.types import CallbackQuery, Message, TelegramObject

from app.config import get_settings
from app.services.channel_gate import (
    alert_gate_api_outage_once,
    check_membership,
    gate_keyboard,
    gate_message_html,
)
from app.services.users import upsert_user

logger = logging.getLogger(__name__)

# Callbacks / commands allowed while gated (language + join check)
_ALLOWED_CALLBACK_PREFIXES = ("lang:set:", "gate:", "myorders:")
# After language chosen: orders/support remain reachable even if user left channel
_POST_GATE_ALLOWED_TEXT = {
    "📋 طلباتي",
    "📋 My Orders",
    "💬 الدعم",
    "💬 دعم",
    "💬 Support",
    "/orders",
    "/support",
    "/help",
    "❓ مساعدة",
    "❓ Help",
}
_ALLOWED_COMMANDS = {"/start", "/lang", "/orders", "/support", "/help"}


class ChannelGateMiddleware(BaseMiddleware):
    """Block non-admin users until language + channel membership are satisfied."""

    async def __call__(
        self,
        handler: Callable[[TelegramObject, Dict[str, Any]], Awaitable[Any]],
        event: TelegramObject,
        data: Dict[str, Any],
    ) -> Any:
        cfg = get_settings()
        user = None
        if isinstance(event, Message):
            user = event.from_user
        elif isinstance(event, CallbackQuery):
            user = event.from_user
        if user is None:
            return await handler(event, data)

        if cfg.is_admin(user.id):
            return await handler(event, data)

        if not cfg.gate_enabled:
            return await handler(event, data)

        session = data.get("session")
        bot: Bot | None = data.get("bot")
        if session is None or bot is None:
            return await handler(event, data)

        db_user, _ = await upsert_user(
            session,
            telegram_id=user.id,
            username=user.username,
            first_name=user.first_name,
            last_name=user.last_name,
        )

        # Language not chosen yet — only allow language callbacks /start
        if db_user.language is None:
            if isinstance(event, CallbackQuery) and (event.data or "").startswith("lang:set:"):
                return await handler(event, data)
            if isinstance(event, Message) and (event.text or "").startswith("/start"):
                return await handler(event, data)
            # Block everything else until language picked
            if isinstance(event, CallbackQuery):
                await event.answer()
            return None

        # Allow gate check + language change while not verified
        if isinstance(event, CallbackQuery):
            data_s = event.data or ""
            if any(data_s.startswith(p) for p in _ALLOWED_CALLBACK_PREFIXES):
                return await handler(event, data)

        if isinstance(event, Message) and (event.text or "").startswith("/start"):
            # /start always reaches handler (stores payload + shows gate)
            return await handler(event, data)

        # Orders / support remain available even if user left the channel
        if isinstance(event, Message):
            txt = (event.text or "").strip()
            if txt in _POST_GATE_ALLOWED_TEXT or txt.split()[0] in _ALLOWED_COMMANDS:
                if not txt.startswith("/shop") and "المتجر" not in txt and "Shop" not in txt:
                    if txt in _POST_GATE_ALLOWED_TEXT or txt.startswith(
                        ("/orders", "/support", "/help")
                    ):
                        return await handler(event, data)
        if isinstance(event, CallbackQuery) and (event.data or "").startswith("myorders:"):
            return await handler(event, data)

        # Force re-check before order creation / payment screens
        force = False
        if isinstance(event, CallbackQuery):
            d = event.data or ""
            if d.startswith("shop:buy:") or d.startswith("shop:paymethods:") or d.startswith("pay:"):
                force = True

        result = await check_membership(bot, session, db_user, force=force)
        if result.api_error:
            await alert_gate_api_outage_once(bot, session, result.reason)

        if result.ok:
            return await handler(event, data)

        lang = db_user.language or "ar"
        text = gate_message_html(lang)
        kb = gate_keyboard(lang)
        if isinstance(event, Message):
            await event.answer(text, reply_markup=kb, parse_mode="HTML")
        elif isinstance(event, CallbackQuery):
            await event.answer()
            try:
                if event.message:
                    await event.message.answer(text, reply_markup=kb, parse_mode="HTML")
            except Exception:
                pass
        return None
