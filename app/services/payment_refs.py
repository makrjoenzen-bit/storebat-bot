from __future__ import annotations

import re
from decimal import Decimal
from typing import Optional

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.config import get_settings
from app.money import D, money6
from app.models import ACTIVE_PAY_STATUSES, Order

_TXID_HEX = re.compile(r"^[a-fA-F0-9]{64}$")
_BINANCE_REF = re.compile(r"^[A-Za-z0-9\-_]{6,128}$")


class DuplicatePaymentRefError(Exception):
    def __init__(self, existing_order_id: int):
        self.existing_order_id = existing_order_id
        super().__init__(
            f"مرجع الدفع مستخدم مسبقاً على الطلب #{existing_order_id}"
        )


class InvalidPaymentRefError(Exception):
    pass


class PayAmountCapExceeded(Exception):
    pass


def assign_unique_pay_amount(base_total: Decimal | float | str, order_id: int) -> Decimal:
    base = D(base_total).quantize(Decimal("0.01"))
    micro = Decimal(order_id % 1_000_000) / Decimal("1000000")
    return money6(base + micro)


async def amount_held_by_active_order(
    session: AsyncSession,
    amount: Decimal,
    *,
    exclude_order_id: Optional[int] = None,
) -> Optional[Order]:
    target = money6(amount)
    stmt = select(Order).where(
        Order.status.in_(ACTIVE_PAY_STATUSES),
        Order.expected_pay_amount.is_not(None),
    )
    if exclude_order_id is not None:
        stmt = stmt.where(Order.id != exclude_order_id)
    result = await session.execute(stmt)
    for order in result.scalars().all():
        if order.expected_pay_amount is None:
            continue
        if money6(order.expected_pay_amount) == target:
            return order
    return None


async def allocate_unique_pay_amount(
    session: AsyncSession,
    base_total: Decimal | float | str,
    order_id: int,
) -> Decimal:
    """
    Unique among ACTIVE orders; increment by 0.000001; hard-cap deviation at
    PAY_AMOUNT_MAX_DEVIATION (default 0.05 USD) from the 2-decimal base.
    """
    cfg = get_settings()
    max_dev = D(cfg.pay_amount_max_deviation)
    base = D(base_total).quantize(Decimal("0.01"))
    candidate = assign_unique_pay_amount(base_total, order_id)
    for _ in range(10_000):
        if candidate - base > max_dev:
            raise PayAmountCapExceeded(
                f"Pay amount deviation exceeds {max_dev} USD"
            )
        clash = await amount_held_by_active_order(
            session, candidate, exclude_order_id=order_id
        )
        if clash is None:
            return candidate
        candidate = money6(candidate + Decimal("0.000001"))
    raise PayAmountCapExceeded("Could not allocate unique pay amount within cap")


def validate_payment_ref_format(ref: str, *, method: str) -> str:
    from app.security.normalize import normalize_binance_ref, normalize_txid

    cleaned = (ref or "").strip()
    if not cleaned:
        raise InvalidPaymentRefError("Empty payment reference")
    if method == "crypto":
        cleaned = normalize_txid(cleaned)
        if not _TXID_HEX.match(cleaned):
            raise InvalidPaymentRefError(
                "معرّف التحويل غير صالح (يتوقع 64 خانة hex)"
            )
    else:
        cleaned = normalize_binance_ref(cleaned)
        if not _BINANCE_REF.match(cleaned):
            raise InvalidPaymentRefError("معرّف Binance غير صالح")
    return cleaned


async def assert_payment_ref_unique(
    session: AsyncSession,
    ref: str,
    *,
    exclude_order_id: Optional[int] = None,
) -> None:
    stmt = select(Order).where(Order.payment_ref == ref)
    if exclude_order_id is not None:
        stmt = stmt.where(Order.id != exclude_order_id)
    existing = (await session.execute(stmt.limit(1))).scalar_one_or_none()
    if existing is not None:
        raise DuplicatePaymentRefError(existing.id)
