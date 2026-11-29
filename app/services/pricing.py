from __future__ import annotations

from dataclasses import dataclass
from decimal import Decimal
from typing import Optional, Sequence

from app.money import D, money, money2
from app.models import BulkPrice, Coupon, Product


@dataclass
class PriceBreakdown:
    unit_price: Decimal
    quantity: int
    subtotal: Decimal
    discount: Decimal
    total: Decimal
    coupon_code: Optional[str] = None


def unit_price_for_qty(product: Product, quantity: int) -> Decimal:
    """Pick best bulk tier unit price for quantity, else product.price."""
    best = D(product.price)
    # Avoid async lazy-load; only use tiers already present on the instance.
    tiers: Sequence[BulkPrice] = product.__dict__.get("bulk_prices") or []
    eligible = [t for t in tiers if t.min_qty <= quantity]
    if eligible:
        best = min(D(t.unit_price) for t in eligible)
    return money2(best)


def clamp_qty(qty: int, stock: int, minimum: int = 1) -> int:
    if stock <= 0:
        return minimum
    return max(minimum, min(qty, stock))


def apply_coupon(
    subtotal: Decimal, coupon: Optional[Coupon]
) -> tuple[Decimal, Decimal]:
    subtotal = money2(subtotal)
    if coupon is None or not coupon.active:
        return Decimal("0.00"), subtotal
    discount = Decimal("0")
    if D(coupon.discount_percent) > 0:
        discount += subtotal * (D(coupon.discount_percent) / Decimal("100"))
    if D(coupon.discount_fixed) > 0:
        discount += D(coupon.discount_fixed)
    discount = money2(min(discount, subtotal))
    total = money2(max(Decimal("0"), subtotal - discount))
    return discount, total


def calculate_total(
    product: Product,
    quantity: int,
    coupon: Optional[Coupon] = None,
) -> PriceBreakdown:
    qty = max(1, quantity)
    unit = unit_price_for_qty(product, qty)
    subtotal = money2(unit * qty)
    discount, total = apply_coupon(subtotal, coupon)
    return PriceBreakdown(
        unit_price=unit,
        quantity=qty,
        subtotal=subtotal,
        discount=discount,
        total=total,
        coupon_code=coupon.code if coupon else None,
    )


__all__ = [
    "PriceBreakdown",
    "unit_price_for_qty",
    "clamp_qty",
    "apply_coupon",
    "calculate_total",
    "money",
]
