from __future__ import annotations

import asyncio
import logging
from typing import Optional

from aiogram import Bot
from aiogram.types import InlineKeyboardButton, InlineKeyboardMarkup
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.config import get_settings
from app.i18n import t
from app.models import Product, ProductSubscription, User
from app.services.users import utcnow

logger = logging.getLogger(__name__)


async def subscribe_product(
    session: AsyncSession, user_id: int, product_id: int
) -> bool:
    """Subscribe user to back-in-stock. Returns False if already active (no-op)."""
    existing = (
        await session.execute(
            select(ProductSubscription).where(
                ProductSubscription.user_id == user_id,
                ProductSubscription.product_id == product_id,
                ProductSubscription.active.is_(True),
                ProductSubscription.notified_at.is_(None),
            )
        )
    ).scalar_one_or_none()
    if existing:
        return False
    # Reactivate or create
    any_row = (
        await session.execute(
            select(ProductSubscription).where(
                ProductSubscription.user_id == user_id,
                ProductSubscription.product_id == product_id,
            )
        )
    ).scalar_one_or_none()
    if any_row:
        any_row.active = True
        any_row.notified_at = None
        any_row.created_at = utcnow()
    else:
        session.add(
            ProductSubscription(user_id=user_id, product_id=product_id, active=True)
        )
    await session.flush()
    return True


async def notify_subscribers(
    bot: Bot,
    session: AsyncSession,
    product: Product,
    *,
    throttle_s: float = 0.05,
) -> dict[str, int]:
    """Send one private message per active un-notified subscriber. Throttled."""
    subs = list(
        (
            await session.execute(
                select(ProductSubscription).where(
                    ProductSubscription.product_id == product.id,
                    ProductSubscription.active.is_(True),
                    ProductSubscription.notified_at.is_(None),
                )
            )
        ).scalars().all()
    )
    cfg = get_settings()
    sent = failed = skipped = 0
    url = f"https://t.me/{cfg.bot_username.lstrip('@')}?start=buy_{product.id}"
    for sub in subs:
        user = await session.get(User, sub.user_id)
        lang = (user.language if user else None) or "ar"
        kb = InlineKeyboardMarkup(
            inline_keyboard=[
                [InlineKeyboardButton(text=t(lang, "buy_now"), url=url)]
            ]
        )
        from app.telegram_safe import safe_send_message
        from app.security.html_safe import h

        ok = await safe_send_message(
            bot,
            sub.user_id,
            t(lang, "notify_ready", name=h(product.name)),
            reply_markup=kb,
            parse_mode="HTML",
        )
        if ok:
            sub.notified_at = utcnow()
            sub.active = False
            sent += 1
        else:
            skipped += 1
            sub.notified_at = utcnow()
            sub.active = False
        await asyncio.sleep(throttle_s)
    await session.flush()
    return {"sent": sent, "failed": failed, "skipped": skipped}
