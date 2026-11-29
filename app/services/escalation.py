from __future__ import annotations

import asyncio
import logging
from datetime import datetime, timedelta, timezone
from typing import Awaitable, Callable, Optional

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import selectinload

from app.db import SessionLocal
from app.keyboards.shop import admin_review_kb, retry_fulfill_kb
from app.models import Order, OrderStatus
from app.services.pricing import money

logger = logging.getLogger(__name__)

Clock = Callable[[], datetime]
AdminNotifyFn = Callable[[int, str, object], Awaitable[None]]


def utcnow() -> datetime:
    return datetime.now(timezone.utc).replace(tzinfo=None)


ESCALATION_STATUSES = (
    OrderStatus.SHAM_PENDING_REVIEW,
    OrderStatus.AWAITING_MANUAL_DELIVERY,
    OrderStatus.PAID_AWAITING_FULFILLMENT,
)


def _age_minutes(created_at: datetime, now: datetime) -> float:
    if created_at.tzinfo is not None:
        created_at = created_at.replace(tzinfo=None)
    return max(0.0, (now - created_at).total_seconds() / 60.0)


def reminder_html(order: Order, age_min: float) -> str:
    product = order.product.name if order.product else "?"
    return (
        f"⏰ <b>تذكير طلب معلّق</b>\n"
        f"Order <b>#{order.id}</b>\n"
        f"🏷 {product} × {order.quantity}\n"
        f"💰 {money(order.total)}\n"
        f"⏱ العمر: {int(age_min)} دقيقة\n"
        f"Status: {order.status.value}\n\n"
        f"يحتاج مراجعة خلال 30 دقيقة إلى ساعة 🙏"
    )


async def send_escalation_reminders(
    session: AsyncSession,
    admin_ids: list[int],
    notify_admin: AdminNotifyFn,
    *,
    now: Optional[datetime] = None,
) -> dict[str, list[int]]:
    """
    Send 30-min and 50-min reminders once each (flags survive restarts).
    """
    now = now or utcnow()
    result = await session.execute(
        select(Order)
        .where(Order.status.in_(list(ESCALATION_STATUSES)))
        .options(selectinload(Order.product))
    )
    sent_30: list[int] = []
    sent_50: list[int] = []
    for order in result.scalars().all():
        age = _age_minutes(order.created_at, now)
        kb = (
            retry_fulfill_kb(order.id)
            if order.status == OrderStatus.PAID_AWAITING_FULFILLMENT
            else admin_review_kb(order.id)
        )
        if age >= 30 and not order.reminded_30:
            text = reminder_html(order, age)
            for admin_id in admin_ids:
                try:
                    await notify_admin(admin_id, text, kb)
                except Exception:
                    logger.exception("escalation 30 notify failed")
            order.reminded_30 = True
            sent_30.append(order.id)
        if age >= 50 and not order.reminded_50:
            text = reminder_html(order, age)
            for admin_id in admin_ids:
                try:
                    await notify_admin(admin_id, text, kb)
                except Exception:
                    logger.exception("escalation 50 notify failed")
            order.reminded_50 = True
            sent_50.append(order.id)
    await session.flush()
    return {"30": sent_30, "50": sent_50}


async def escalation_loop(
    admin_ids: list[int],
    notify_admin: AdminNotifyFn,
    *,
    interval_seconds: float = 60.0,
    clock: Clock = utcnow,
    stop_event: Optional[asyncio.Event] = None,
) -> None:
    while True:
        if stop_event and stop_event.is_set():
            return
        try:
            async with SessionLocal() as session:
                await send_escalation_reminders(
                    session, admin_ids, notify_admin, now=clock()
                )
                await session.commit()
        except Exception:
            logger.exception("escalation_loop iteration failed")
        try:
            await asyncio.wait_for(
                (stop_event.wait() if stop_event else asyncio.sleep(interval_seconds)),
                timeout=interval_seconds,
            )
            if stop_event and stop_event.is_set():
                return
        except asyncio.TimeoutError:
            continue
