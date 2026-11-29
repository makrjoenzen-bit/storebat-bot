from __future__ import annotations

import asyncio
import logging
from dataclasses import dataclass
from typing import Awaitable, Callable, Optional

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.models import Order, User

logger = logging.getLogger(__name__)


@dataclass
class BroadcastResult:
    sent: int = 0
    skipped_blocked: int = 0
    failed: int = 0


async def list_broadcast_user_ids(session: AsyncSession) -> list[int]:
    banned = {
        row[0]
        for row in (
            await session.execute(
                select(User.telegram_id).where(User.is_banned.is_(True))
            )
        ).all()
    }
    result = await session.execute(select(Order.user_id).distinct())
    ids = [uid for (uid,) in result.all() if uid not in banned]
    result2 = await session.execute(
        select(User.telegram_id).where(User.is_banned.is_(False))
    )
    for (uid,) in result2.all():
        if uid not in ids and uid not in banned:
            ids.append(uid)
    return ids


async def run_broadcast(
    user_ids: list[int],
    send: Callable[[int], Awaitable[bool]],
    *,
    throttle_s: float = 0.05,
    on_progress: Optional[Callable[[int, int], Awaitable[None]]] = None,
) -> BroadcastResult:
    """
    Throttled broadcast. send() returns False when user blocked the bot.
    Respects Telegram soft limits (~20 msg/s default via throttle).
    """
    result = BroadcastResult()
    total = len(user_ids)
    for i, uid in enumerate(user_ids, start=1):
        try:
            ok = await send(uid)
            if ok:
                result.sent += 1
            else:
                result.skipped_blocked += 1
        except Exception:
            logger.exception("broadcast failed for %s", uid)
            result.failed += 1
        if on_progress and i % 25 == 0:
            await on_progress(i, total)
        await asyncio.sleep(throttle_s)
    return result
