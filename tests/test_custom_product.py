from __future__ import annotations

import pytest
from sqlalchemy.ext.asyncio import AsyncSession

from app.models import DeliveryType, Order, OrderStatus, Product, ProductSource
from app.services.catalog import add_stock_lines, available_stock, get_product
from app.services.fulfillment import (
    ManualDeliveryRequired,
    fulfill_order,
    mark_manual_delivery,
)


@pytest.mark.asyncio
async def test_custom_stock_product_create_and_pop(session: AsyncSession) -> None:
    product = Product(
        name="Netflix 1M",
        price=3.5,
        warranty="Replacement 24h",
        description="Ready accounts",
        stock=0,
        source=ProductSource.CUSTOM,
        delivery_type=DeliveryType.STOCK,
        visible=True,
    )
    session.add(product)
    await session.flush()

    added = await add_stock_lines(
        session,
        product.id,
        ["acc1:pass1", "acc2:pass2", "acc3:pass3", ""],
    )
    assert added == 3

    product = await get_product(session, product.id)
    assert product is not None
    assert await available_stock(product) == 3
    assert product.stock == 3

    order = Order(
        user_id=77,
        username="buyer2",
        product_id=product.id,
        quantity=2,
        unit_price=3.5,
        total=7.0,
        status=OrderStatus.AWAITING_PAYMENT,
        idempotency_key=f"order-pending",
    )
    session.add(order)
    await session.flush()
    order.idempotency_key = f"order-{order.id}"
    order.product = product
    await session.flush()

    credentials = await fulfill_order(session, order, client=None)
    assert credentials == ["acc1:pass1", "acc2:pass2"]
    assert order.status == OrderStatus.DELIVERED
    assert product.stock == 1

    from sqlalchemy import select

    from app.models import StockItem
    from app.services.crypto_box import decrypt_text

    rows = list((await session.execute(select(StockItem))).scalars().all())
    assert [(decrypt_text(r.content), r.used, r.order_id) for r in rows] == [
        ("acc1:pass1", True, order.id),
        ("acc2:pass2", True, order.id),
        ("acc3:pass3", False, None),
    ]
    leftover = sum(1 for r in rows if not r.used)
    assert leftover == 1
    assert all(r.content.startswith("enc:") for r in rows)


@pytest.mark.asyncio
async def test_custom_manual_delivery(session: AsyncSession) -> None:
    product = Product(
        name="Custom License",
        price=20.0,
        warranty="Lifetime",
        description="Admin delivers manually",
        stock=10,
        source=ProductSource.CUSTOM,
        delivery_type=DeliveryType.MANUAL,
        visible=True,
    )
    session.add(product)
    await session.flush()

    order = Order(
        user_id=88,
        username="manual_buyer",
        product_id=product.id,
        quantity=1,
        unit_price=20.0,
        total=20.0,
        status=OrderStatus.SHAM_PENDING_REVIEW,
        idempotency_key="tmp",
    )
    session.add(order)
    await session.flush()
    order.idempotency_key = f"order-{order.id}"
    order.product = product

    with pytest.raises(ManualDeliveryRequired):
        await fulfill_order(session, order, client=None)

    assert order.status == OrderStatus.AWAITING_MANUAL_DELIVERY

    lines = await mark_manual_delivery(
        session,
        order,
        "license-key-AAA\nextra-note:ok",
    )
    assert lines == ["license-key-AAA", "extra-note:ok"]
    assert order.status == OrderStatus.DELIVERED
    assert order.delivery_payload and order.delivery_payload.startswith("enc:")
    from app.services.crypto_box import decrypt_text

    assert decrypt_text(order.delivery_payload) == "license-key-AAA\nextra-note:ok"
    assert product.stock == 9
