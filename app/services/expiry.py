from __future__ import annotations

import asyncio
import logging
from datetime import datetime, timedelta, timezone
from typing import Awaitable, Callable, Optional

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import selectinload

from app.config import get_settings
from app.db import SessionLocal
from app.models import NON_EXPIRABLE_STATUSES, Order, OrderStatus, Product

logger = logging.getLogger(__name__)

Clock = Callable[[], datetime]
NotifyFn = Callable[[int, str], Awaitable[None]]


def utcnow() -> datetime:
    return datetime.now(timezone.utc).replace(tzinfo=None)


async def expire_stale_orders(
    session: AsyncSession,
    *,
    now: Optional[datetime] = None,
    expiry_minutes: Optional[int] = None,
    notify: Optional[NotifyFn] = None,
) -> list[int]:
    """
    Expire unpaid orders older than ORDER_EXPIRY_MINUTES.
    Never touches SHAM_PENDING_REVIEW / PAID_AWAITING_FULFILLMENT / BUYING / POLLING.
    Releases expected_pay_amount (set NULL). Notifies customer once.
    """
    cfg = get_settings()
    minutes = expiry_minutes if expiry_minutes is not None else cfg.order_expiry_minutes
    cutoff = (now or utcnow()) - timedelta(minutes=minutes)

    result = await session.execute(
        select(Order)
        .where(
            Order.status.in_(
                [OrderStatus.DRAFT, OrderStatus.AWAITING_PAYMENT]
            ),
            Order.created_at < cutoff,
        )
        .options(selectinload(Order.product))
    )
    expired_ids: list[int] = []
    for order in result.scalars().all():
        if order.status in NON_EXPIRABLE_STATUSES:
            continue
        order.status = OrderStatus.EXPIRED
        order.expected_pay_amount = None
        # Reserved stock for STOCK products is claimed only at fulfill time,
        # so nothing to release there; clear any soft holds via expected_pay_amount.
        expired_ids.append(order.id)
        if not order.expiry_notified and notify is not None:
            try:
                await notify(
                    order.user_id,
                    f"انتهت مهلة الطلب #{order.id}. يمكنك إنشاء طلب جديد 🔄",
                )
                order.expiry_notified = True
            except Exception:
                logger.exception("expiry notify failed for order %s", order.id)
        else:
            order.expiry_notified = True
    await session.flush()
    return expired_ids


async def expiry_loop(
    notify: NotifyFn,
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
                await expire_stale_orders(session, now=clock(), notify=notify)
                await session.commit()
        except Exception:
            logger.exception("expiry_loop iteration failed")
        try:
            await asyncio.wait_for(
                (stop_event.wait() if stop_event else asyncio.sleep(interval_seconds)),
                timeout=interval_seconds,
            )
            if stop_event and stop_event.is_set():
                return
        except asyncio.TimeoutError:
            continue
