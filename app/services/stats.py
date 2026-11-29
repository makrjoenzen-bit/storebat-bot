from __future__ import annotations

from collections import Counter
from datetime import datetime, timedelta, timezone
from decimal import Decimal
from typing import Optional

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import selectinload

from app.money import D, money2
from app.models import Order, OrderStatus, Product
from app.services.pricing import money


def utcnow() -> datetime:
    return datetime.now(timezone.utc).replace(tzinfo=None)


async def build_stats(
    session: AsyncSession, *, now: Optional[datetime] = None
) -> str:
    now = now or utcnow()
    windows = {
        "اليوم": now - timedelta(days=1),
        "7 أيام": now - timedelta(days=7),
        "30 يوم": now - timedelta(days=30),
    }
    lines = ["📊 <b>إحصائيات</b>\n"]
    for label, since in windows.items():
        result = await session.execute(
            select(Order)
            .where(
                Order.created_at >= since,
                Order.status == OrderStatus.DELIVERED,
            )
            .options(selectinload(Order.product))
        )
        orders = list(result.scalars().all())
        revenue = money2(sum((D(o.total) for o in orders), Decimal("0")))
        profit = money2(
            sum(
                (
                    D(o.total) - D(o.cost_at_purchase or 0)
                    for o in orders
                    if o.cost_at_purchase is not None
                ),
                Decimal("0"),
            )
        )
        lines.append(
            f"<b>{label}</b>: {len(orders)} طلب · إيراد {money(revenue)} · "
            f"ربح تقديري {money(profit)}"
        )

    # Top products (30d)
    since30 = now - timedelta(days=30)
    result = await session.execute(
        select(Order)
        .where(Order.created_at >= since30, Order.status == OrderStatus.DELIVERED)
        .options(selectinload(Order.product))
    )
    counter: Counter[str] = Counter()
    for o in result.scalars().all():
        name = o.product.name if o.product else "?"
        counter[name] += o.quantity
    lines.append("\n<b>أكثر المنتجات (30ي)</b>")
    if not counter:
        lines.append("—")
    else:
        for name, qty in counter.most_common(5):
            lines.append(f"• {name}: {qty}")

    pending = (
        await session.execute(
            select(func.count())
            .select_from(Order)
            .where(
                Order.status.in_(
                    [
                        OrderStatus.SHAM_PENDING_REVIEW,
                        OrderStatus.PAID_AWAITING_FULFILLMENT,
                        OrderStatus.AWAITING_MANUAL_DELIVERY,
                        OrderStatus.BUYING,
                        OrderStatus.POLLING,
                    ]
                )
            )
        )
    ).scalar_one()
    lines.append(f"\n⏳ معلّق الآن: <b>{pending}</b>")
    return "\n".join(lines)
