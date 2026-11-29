from __future__ import annotations

import logging
from typing import Awaitable, Callable, Optional

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import selectinload

from app.models import Product
from app.services.catalog import available_stock

logger = logging.getLogger(__name__)

AdminNotify = Callable[[int, str], Awaitable[None]]


async def check_low_stock_alerts(
    session: AsyncSession,
    admin_ids: list[int],
    notify: AdminNotify,
    *,
    product_id: Optional[int] = None,
) -> list[int]:
    """Alert once when stock crosses below threshold; reset flag when restocked."""
    stmt = select(Product).options(selectinload(Product.stock_items))
    if product_id is not None:
        stmt = stmt.where(Product.id == product_id)
    products = list((await session.execute(stmt)).scalars().all())
    alerted: list[int] = []
    for product in products:
        stock = await available_stock(product)
        threshold = product.low_stock_threshold or 3
        if stock > threshold:
            if product.low_stock_alerted:
                product.low_stock_alerted = False
            continue
        if stock <= threshold and not product.low_stock_alerted:
            text = (
                f"📉 مخزون منخفض: <b>{product.name}</b> "
                f"(#{product.id}) — المتبقي {stock} / حد {threshold}"
            )
            for admin_id in admin_ids:
                try:
                    await notify(admin_id, text)
                except Exception:
                    logger.exception("low stock notify failed")
            product.low_stock_alerted = True
            alerted.append(product.id)
    await session.flush()
    return alerted
