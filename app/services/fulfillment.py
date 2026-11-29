from __future__ import annotations

import logging
import uuid
from typing import Optional

from sqlalchemy import select, text
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import selectinload

from app.models import (
    SETTING_LOW_BALANCE_ALERTED,
    DeliveryType,
    Order,
    OrderStatus,
    Product,
    ProductSource,
)
from app.money import D
from app.providers.base import Provider
from app.providers.storebat_provider import StoreBatProvider
from app.services.crypto_box import decrypt_lines, decrypt_text, encrypt_text
from app.services.delivery_format import delivery_copy_kb, format_delivery_message
from app.services.settings_svc import set_setting
from app.services.state_machine import IllegalTransition, transition
from app.storebat import StoreBatClient, StoreBatError, StoreBatLowBalanceError

logger = logging.getLogger(__name__)

__all__ = [
    "ManualDeliveryRequired",
    "FulfillmentError",
    "MarginError",
    "PartialDelivery",
    "ensure_idempotency_key",
    "get_order",
    "pop_local_stock",
    "fulfill_order",
    "mark_manual_delivery",
    "format_delivery_message",
    "delivery_copy_kb",
    "list_resumable_orders",
    "apply_status",
]


class ManualDeliveryRequired(Exception):
    """Custom product needs admin to paste credentials."""


class FulfillmentError(Exception):
    pass


class MarginError(FulfillmentError):
    """Sell price is not above StoreBat cost."""


class PartialDelivery(FulfillmentError):
    """Supplier returned fewer items than ordered."""

    def __init__(self, credentials: list[str], missing: int):
        self.credentials = credentials
        self.missing = missing
        super().__init__(f"Partial delivery: got {len(credentials)}, missing {missing}")


def ensure_idempotency_key(order: Order) -> str:
    if order.idempotency_key:
        return order.idempotency_key
    order.idempotency_key = str(uuid.uuid4())
    return order.idempotency_key


def apply_status(order: Order, target: OrderStatus) -> OrderStatus:
    """Idempotent status transition via central state machine."""
    try:
        order.status = transition(order.status, target)
    except IllegalTransition:
        raise FulfillmentError(
            f"Illegal transition {order.status.value} -> {target.value}"
        ) from None
    return order.status


async def get_order(session: AsyncSession, order_id: int) -> Optional[Order]:
    result = await session.execute(
        select(Order)
        .where(Order.id == order_id)
        .options(
            selectinload(Order.product).selectinload(Product.stock_items),
            selectinload(Order.product).selectinload(Product.bulk_prices),
        )
    )
    return result.scalar_one_or_none()


async def pop_local_stock(
    session: AsyncSession,
    product: Product,
    quantity: int,
    order_id: int,
) -> list[str]:
    claimed = await _claim_stock_rows(session, product.id, quantity, order_id)
    if len(claimed) < quantity:
        raise FulfillmentError(
            f"Not enough local stock (need {quantity}, have {len(claimed)})"
        )
    credentials = [decrypt_text(content) for _, content in claimed]
    await session.refresh(product)
    return credentials


async def _claim_stock_rows(
    session: AsyncSession,
    product_id: int,
    quantity: int,
    order_id: int,
) -> list[tuple[int, str]]:
    await session.flush()
    bind = session.get_bind()
    if bind is not None and bind.dialect.name == "sqlite":
        try:
            await session.execute(text("BEGIN IMMEDIATE"))
        except Exception:
            pass

    rows: list[tuple[int, str]] = []
    for _ in range(quantity):
        result = await session.execute(
            text(
                """
                UPDATE stock_items
                SET used = 1, order_id = :oid
                WHERE id = (
                    SELECT id FROM stock_items
                    WHERE product_id = :pid AND used = 0
                    ORDER BY id ASC
                    LIMIT 1
                )
                RETURNING id, content
                """
            ),
            {"oid": order_id, "pid": product_id},
        )
        row = result.first()
        if row is None:
            return rows
        rows.append((int(row[0]), str(row[1])))

    await session.execute(
        text(
            "UPDATE products SET stock = CASE "
            "WHEN stock >= :q THEN stock - :q ELSE 0 END "
            "WHERE id = :pid"
        ),
        {"q": len(rows), "pid": product_id},
    )
    await session.flush()
    return rows


def _as_provider(client: Optional[StoreBatClient | Provider]) -> Optional[Provider]:
    if client is None:
        return None
    if isinstance(client, Provider):
        return client
    return StoreBatProvider(client)


_CLAIMABLE = {
    OrderStatus.PAID_AWAITING_FULFILLMENT,
    OrderStatus.AWAITING_PAYMENT,  # auto-verified paste path
    OrderStatus.SHAM_PENDING_REVIEW,
    OrderStatus.POLLING,
}


async def claim_for_fulfillment(session: AsyncSession, order: Order) -> bool:
    """
    Atomically claim order for fulfillment (BUYING).
    Returns False if another worker already claimed / illegal state.
    """
    if order.status == OrderStatus.DELIVERED and order.delivery_payload:
        return True  # idempotent deliver path
    if order.status == OrderStatus.BUYING:
        return False
    if order.status not in _CLAIMABLE and order.status != OrderStatus.AWAITING_MANUAL_DELIVERY:
        # Allow transition via apply_status check
        if order.status not in {
            OrderStatus.PAID_AWAITING_FULFILLMENT,
            OrderStatus.AWAITING_PAYMENT,
            OrderStatus.SHAM_PENDING_REVIEW,
            OrderStatus.EXPIRED,
            OrderStatus.FAILED,
        }:
            return False
    # Normalize to PAID then BUYING when coming from payment states
    if order.status in {
        OrderStatus.AWAITING_PAYMENT,
        OrderStatus.SHAM_PENDING_REVIEW,
        OrderStatus.EXPIRED,
        OrderStatus.FAILED,
        OrderStatus.AWAITING_RECEIPT,
    }:
        try:
            apply_status(order, OrderStatus.PAID_AWAITING_FULFILLMENT)
        except Exception:
            order.status = OrderStatus.PAID_AWAITING_FULFILLMENT
        await session.flush()
    # SQLAlchemy Enum stores member *names* (BUYING), not values (buying)
    result = await session.execute(
        text(
            "UPDATE orders SET status = :buying WHERE id = :oid AND status = :paid"
        ),
        {
            "buying": OrderStatus.BUYING.name,
            "oid": order.id,
            "paid": OrderStatus.PAID_AWAITING_FULFILLMENT.name,
        },
    )
    if result.rowcount != 1:
        await session.refresh(order)
        return order.status == OrderStatus.DELIVERED
    order.status = OrderStatus.BUYING
    order.last_error = None
    await session.flush()
    # Release write lock before external I/O
    await session.commit()
    return True


async def fulfill_order(
    session: AsyncSession,
    order: Order,
    client: Optional[StoreBatClient | Provider],
) -> list[str]:
    """
    Deliver product for an approved/paid order.
    Idempotent: DELIVERED orders return stored credentials.
    Low-balance / mid-buy failures leave PAID_AWAITING_FULFILLMENT.
    Partial supplier delivery: store what exists, keep order open, raise PartialDelivery.
    Commits BUYING state before StoreBat network calls.
    """
    product = order.product
    if product is None:
        raise FulfillmentError("Order has no product")

    if order.status == OrderStatus.DELIVERED and order.delivery_payload:
        return decrypt_lines(order.delivery_payload)

    if order.status == OrderStatus.BUYING:
        raise FulfillmentError("Order fulfillment already in progress")

    credentials: list[str] = []
    ensure_idempotency_key(order)
    provider = _as_provider(client)

    if product.source == ProductSource.STOREBAT or product.delivery_type == DeliveryType.API:
        if provider is None:
            raise FulfillmentError("StoreBat client not configured")
        if not product.storebat_id:
            raise FulfillmentError("Product missing storebat_id")

        if not await claim_for_fulfillment(session, order):
            if order.status == OrderStatus.DELIVERED and order.delivery_payload:
                return decrypt_lines(order.delivery_payload)
            raise FulfillmentError("Could not claim order for fulfillment")

        try:
            quote = await provider.quote(int(product.storebat_id), order.quantity)
            cost = quote.total if quote.total > 0 else quote.unit_price * order.quantity
            order.cost_at_purchase = float(D(cost))
            if D(order.total) <= D(cost):
                apply_status(order, OrderStatus.PAID_AWAITING_FULFILLMENT)
                order.last_error = (
                    f"Margin check failed: sell={order.total} cost={cost}"
                )
                await session.flush()
                raise MarginError(order.last_error)

            remote = await provider.buy(
                product_id=int(product.storebat_id),
                quantity=order.quantity,
                idempotency_key=order.idempotency_key or ensure_idempotency_key(order),
            )
            order.remote_order_id = remote.order_id
            if remote.delivery:
                credentials = list(remote.delivery)
            elif remote.order_id:
                apply_status(order, OrderStatus.POLLING)
                await session.flush()
                waited = await provider.wait_until_delivered(remote.order_id)
                credentials = list(waited.delivery)
                order.remote_order_id = waited.order_id
            await set_setting(session, SETTING_LOW_BALANCE_ALERTED, "0")
        except StoreBatLowBalanceError as exc:
            apply_status(order, OrderStatus.PAID_AWAITING_FULFILLMENT)
            order.last_error = str(exc)
            await session.flush()
            raise
        except MarginError:
            raise
        except StoreBatError as exc:
            apply_status(order, OrderStatus.PAID_AWAITING_FULFILLMENT)
            order.last_error = str(exc)
            await session.flush()
            raise
        except Exception as exc:
            apply_status(order, OrderStatus.PAID_AWAITING_FULFILLMENT)
            order.last_error = str(exc)
            await session.flush()
            raise

        # Partial delivery: keep what we got, leave order open for remainder
        if credentials and len(credentials) < order.quantity:
            already = decrypt_lines(order.delivery_payload) if order.delivery_payload else []
            merged = already + credentials
            order.delivery_payload = encrypt_text("\n".join(merged))
            order.delivered_qty = len(merged)
            missing = order.quantity - len(merged)
            apply_status(order, OrderStatus.PAID_AWAITING_FULFILLMENT)
            order.last_error = f"Partial delivery: missing {missing}"
            await session.flush()
            raise PartialDelivery(merged, missing)

    elif product.delivery_type == DeliveryType.STOCK:
        if not await claim_for_fulfillment(session, order):
            if order.status == OrderStatus.DELIVERED and order.delivery_payload:
                return decrypt_lines(order.delivery_payload)
            raise FulfillmentError("Could not claim order for fulfillment")
        remaining = max(0, order.quantity - (order.delivered_qty or 0))
        need = remaining or order.quantity
        try:
            claimed = await _claim_stock_rows(session, product.id, need, order.id)
            credentials = [decrypt_text(c) for _, c in claimed]
            await session.refresh(product)
            if len(credentials) < need:
                if credentials:
                    already = (
                        decrypt_lines(order.delivery_payload)
                        if order.delivery_payload
                        else []
                    )
                    merged = already + credentials
                    order.delivery_payload = encrypt_text("\n".join(merged))
                    order.delivered_qty = len(merged)
                    missing = order.quantity - len(merged)
                    apply_status(order, OrderStatus.PAID_AWAITING_FULFILLMENT)
                    order.last_error = f"Partial stock: missing {missing}"
                    await session.flush()
                    raise PartialDelivery(merged, missing)
                apply_status(order, OrderStatus.PAID_AWAITING_FULFILLMENT)
                order.last_error = "Not enough local stock"
                await session.flush()
                raise FulfillmentError(order.last_error)
        except PartialDelivery:
            raise
        except FulfillmentError:
            raise
        except Exception as exc:
            apply_status(order, OrderStatus.PAID_AWAITING_FULFILLMENT)
            order.last_error = str(exc)
            await session.flush()
            raise

    elif product.delivery_type == DeliveryType.MANUAL:
        apply_status(order, OrderStatus.AWAITING_MANUAL_DELIVERY)
        await session.flush()
        raise ManualDeliveryRequired()

    else:
        raise FulfillmentError(f"Unknown delivery type: {product.delivery_type}")

    order.delivery_payload = encrypt_text("\n".join(credentials))
    order.delivered_qty = len(credentials)
    apply_status(order, OrderStatus.DELIVERED)
    order.last_error = None
    if product.source == ProductSource.STOREBAT and product.stock >= order.quantity:
        product.stock -= order.quantity
    await session.flush()
    return credentials


async def mark_manual_delivery(
    session: AsyncSession,
    order: Order,
    credentials_text: str,
) -> list[str]:
    lines = [ln.strip() for ln in credentials_text.splitlines() if ln.strip()]
    if not lines:
        raise FulfillmentError("Empty credentials")
    order.delivery_payload = encrypt_text("\n".join(lines))
    order.delivered_qty = len(lines)
    apply_status(order, OrderStatus.DELIVERED)
    order.last_error = None
    product = order.product
    if product and product.stock > 0:
        product.stock = max(0, product.stock - order.quantity)
    await session.flush()
    return lines


async def list_resumable_orders(session: AsyncSession) -> list[Order]:
    result = await session.execute(
        select(Order)
        .where(
            Order.status.in_(
                [
                    OrderStatus.BUYING,
                    OrderStatus.POLLING,
                    OrderStatus.PAID_AWAITING_FULFILLMENT,
                ]
            )
        )
        .options(selectinload(Order.product))
        .order_by(Order.id.asc())
    )
    return list(result.scalars().all())
