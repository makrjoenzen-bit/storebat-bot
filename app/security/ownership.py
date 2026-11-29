from __future__ import annotations

from typing import Optional

from sqlalchemy.ext.asyncio import AsyncSession

from app.models import Order, OrderStatus


class OwnershipError(Exception):
    pass


class StaleActionError(Exception):
    pass


async def require_order_owner(
    session: AsyncSession,
    order_id: int,
    user_id: int,
    *,
    allowed_statuses: Optional[set[OrderStatus]] = None,
) -> Order:
    order = await session.get(Order, order_id)
    if order is None or order.user_id != user_id:
        raise OwnershipError("order not owned")
    if allowed_statuses is not None and order.status not in allowed_statuses:
        raise StaleActionError(f"unexpected status {order.status.value}")
    return order
