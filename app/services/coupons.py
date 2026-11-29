from __future__ import annotations

from datetime import datetime, timezone
from decimal import Decimal
from typing import Optional

from sqlalchemy import func, select, text
from sqlalchemy.ext.asyncio import AsyncSession

from app.money import D, money2
from app.models import Coupon, CouponRedemption, Order, OrderStatus


class CouponError(Exception):
    pass


def utcnow() -> datetime:
    return datetime.now(timezone.utc).replace(tzinfo=None)


async def validate_coupon_for_user(
    session: AsyncSession,
    coupon: Coupon,
    *,
    user_id: int,
    subtotal: Decimal,
    now: Optional[datetime] = None,
) -> None:
    if not coupon.active:
        raise CouponError("الكوبون غير مفعّل")
    if coupon.max_uses and coupon.uses >= coupon.max_uses:
        raise CouponError("تم استنفاد استخدامات الكوبون")
    now = now or utcnow()
    if coupon.expires_at and coupon.expires_at < now:
        raise CouponError("انتهت صلاحية الكوبون")
    if D(coupon.min_order) > 0 and money2(subtotal) < money2(coupon.min_order):
        raise CouponError(f"الحد الأدنى للطلب {coupon.min_order}")
    if coupon.per_user_limit and coupon.per_user_limit > 0:
        used = (
            await session.execute(
                select(func.count())
                .select_from(CouponRedemption)
                .where(
                    CouponRedemption.coupon_id == coupon.id,
                    CouponRedemption.user_id == user_id,
                )
            )
        ).scalar_one()
        # Also count delivered/paid orders with this coupon
        used_orders = (
            await session.execute(
                select(func.count())
                .select_from(Order)
                .where(
                    Order.coupon_id == coupon.id,
                    Order.user_id == user_id,
                    Order.status.in_(
                        [
                            OrderStatus.DELIVERED,
                            OrderStatus.PAID_AWAITING_FULFILLMENT,
                            OrderStatus.BUYING,
                            OrderStatus.POLLING,
                            OrderStatus.AWAITING_MANUAL_DELIVERY,
                            OrderStatus.SHAM_PENDING_REVIEW,
                        ]
                    ),
                )
            )
        ).scalar_one()
        if max(used, used_orders) >= coupon.per_user_limit:
            raise CouponError("وصلت للحد الأقصى لاستخدام هذا الكوبون")


def clamp_coupon_total(
    *,
    subtotal: Decimal,
    discounted_total: Decimal,
    min_cost: Optional[Decimal] = None,
) -> Decimal:
    """Ensure coupon never pushes sell price <= known cost."""
    total = money2(discounted_total)
    if min_cost is not None and total <= money2(min_cost):
        raise CouponError("الكوبون يجعل السعر ≤ التكلفة")
    return total


async def consume_coupon_use(
    session: AsyncSession,
    coupon_id: int,
    *,
    user_id: int,
    order_id: int,
) -> bool:
    """
    Atomically increment coupon.uses when under max_uses (0 = unlimited).
    Also records CouponRedemption (UNIQUE per coupon/user/order).
    Returns False if exhausted or already redeemed for this order.
    """
    result = await session.execute(
        text(
            "UPDATE coupons SET uses = uses + 1 WHERE id = :cid "
            "AND active = 1 AND (max_uses = 0 OR uses < max_uses)"
        ),
        {"cid": coupon_id},
    )
    if result.rowcount != 1:
        return False
    session.add(
        CouponRedemption(coupon_id=coupon_id, user_id=user_id, order_id=order_id)
    )
    try:
        await session.flush()
    except Exception:
        return False
    return True
