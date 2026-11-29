from __future__ import annotations

import time
from collections import defaultdict, deque
from typing import Any, Awaitable, Callable, Deque, Dict

from aiogram import BaseMiddleware
from aiogram.types import CallbackQuery, Message, TelegramObject
from sqlalchemy import select

from app.config import get_settings
from app.models import User


class RateLimitBanMiddleware(BaseMiddleware):
    """Per-user rate limit + ban check. Admins are never limited."""

    def __init__(self) -> None:
        self._hits: Dict[int, Deque[float]] = defaultdict(deque)

    async def __call__(
        self,
        handler: Callable[[TelegramObject, Dict[str, Any]], Awaitable[Any]],
        event: TelegramObject,
        data: Dict[str, Any],
    ) -> Any:
        user = None
        if isinstance(event, Message):
            user = event.from_user
        elif isinstance(event, CallbackQuery):
            user = event.from_user
        if user is None:
            return await handler(event, data)

        cfg = get_settings()
        if cfg.is_admin(user.id):
            return await handler(event, data)

        session = data.get("session")
        if session is not None:
            profile = await session.get(User, user.id)
            if profile and profile.is_banned:
                # Silent: banned users get no replies
                if isinstance(event, CallbackQuery):
                    await event.answer()
                return None

        limit = cfg.rate_limit_per_minute
        now = time.monotonic()
        q = self._hits[user.id]
        while q and now - q[0] > 60.0:
            q.popleft()
        if len(q) >= limit:
            if isinstance(event, Message):
                await event.answer("⏳ يرجى التريّث قليلاً ثم المحاولة مجدداً.")
            elif isinstance(event, CallbackQuery):
                await event.answer("بطيء شوي 🙏", show_alert=True)
            return None
        q.append(now)
        return await handler(event, data)
