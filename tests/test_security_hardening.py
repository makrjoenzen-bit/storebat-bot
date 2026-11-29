from __future__ import annotations

import asyncio
import uuid

import pytest
from pytest_httpx import HTTPXMock
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.models import (
    DeliveryType,
    Order,
    OrderStatus,
    PaymentMethod,
    Product,
    ProductSource,
    StockItem,
)
from app.services.catalog import add_stock_lines, get_product
from app.services.crypto_box import decrypt_text, encrypt_text
from app.services.fulfillment import (
    MarginError,
    fulfill_order,
)
from app.services.payment_refs import (
    DuplicatePaymentRefError,
    InvalidPaymentRefError,
    assert_payment_ref_unique,
    assign_unique_pay_amount,
    validate_payment_ref_format,
)
from app.services.receipts import (
    DuplicateReceiptError,
    ReceiptFingerprint,
    assert_receipt_unique,
    extract_txn_number,
    sha256_bytes,
)
from app.storebat import StoreBatClient, StoreBatLowBalanceError


@pytest.mark.asyncio
async def test_duplicate_sham_receipt_rejected(session: AsyncSession) -> None:
    product = Product(
        name="P",
        price=1.0,
        source=ProductSource.CUSTOM,
        delivery_type=DeliveryType.MANUAL,
        stock=5,
        visible=True,
    )
    session.add(product)
    await session.flush()

    first = Order(
        user_id=1,
        product_id=product.id,
        quantity=1,
        unit_price=1.0,
        total=1.0,
        status=OrderStatus.SHAM_PENDING_REVIEW,
        payment_method=PaymentMethod.SHAM_CASH,
        receipt_file_unique_id="uniq-abc",
        receipt_sha256=sha256_bytes(b"pdf-bytes"),
        receipt_txn_number="123456789012",
        idempotency_key=str(uuid.uuid4()),
    )
    session.add(first)
    await session.flush()

    fp = ReceiptFingerprint(
        file_id="file",
        file_unique_id="uniq-abc",
        sha256=None,
        txn_number=None,
        receipt_type="photo",
    )
    with pytest.raises(DuplicateReceiptError) as exc:
        await assert_receipt_unique(session, fp)
    assert exc.value.existing_order_id == first.id

    fp2 = ReceiptFingerprint(
        file_id="file",
        file_unique_id="other",
        sha256=sha256_bytes(b"pdf-bytes"),
        txn_number=None,
        receipt_type="document",
    )
    with pytest.raises(DuplicateReceiptError):
        await assert_receipt_unique(session, fp2)

    assert extract_txn_number("رقم العملية: 9988776655") == "9988776655"


@pytest.mark.asyncio
async def test_duplicate_and_invalid_payment_refs(session: AsyncSession) -> None:
    product = Product(
        name="P",
        price=5.0,
        source=ProductSource.CUSTOM,
        delivery_type=DeliveryType.MANUAL,
        stock=5,
        visible=True,
    )
    session.add(product)
    await session.flush()

    with pytest.raises(InvalidPaymentRefError):
        validate_payment_ref_format("short", method="crypto")
    with pytest.raises(InvalidPaymentRefError):
        validate_payment_ref_format("!!!", method="binance")

    good_txid = "a" * 64
    order = Order(
        user_id=2,
        product_id=product.id,
        quantity=1,
        unit_price=5.0,
        total=5.0,
        status=OrderStatus.AWAITING_PAYMENT,
        payment_method=PaymentMethod.CRYPTO,
        payment_ref=good_txid,
        expected_pay_amount=assign_unique_pay_amount(5.0, 42),
        idempotency_key=str(uuid.uuid4()),
    )
    session.add(order)
    await session.flush()

    with pytest.raises(DuplicatePaymentRefError) as exc:
        await assert_payment_ref_unique(session, good_txid)
    assert exc.value.existing_order_id == order.id

    from decimal import Decimal

    amt = assign_unique_pay_amount(Decimal("10.00"), 432)
    assert amt == Decimal("10.000432")


@pytest.mark.asyncio
async def test_storebat_low_balance_keeps_paid_awaiting_and_retry(
    session: AsyncSession,
    httpx_mock: HTTPXMock,
) -> None:
    product = Product(
        storebat_id=55,
        name="API Item",
        price=10.0,
        stock=3,
        source=ProductSource.STOREBAT,
        delivery_type=DeliveryType.API,
        visible=True,
    )
    session.add(product)
    await session.flush()

    order = Order(
        user_id=9,
        product_id=product.id,
        quantity=1,
        unit_price=10.0,
        total=10.0,
        status=OrderStatus.SHAM_PENDING_REVIEW,
        payment_method=PaymentMethod.SHAM_CASH,
        idempotency_key=str(uuid.uuid4()),
    )
    session.add(order)
    await session.flush()
    order.product = product

    httpx_mock.add_response(
        method="POST",
        url="https://batmanbot.store/api/reseller/quote",
        json={"unit_price": 4.0, "total": 4.0},
    )
    httpx_mock.add_response(
        method="POST",
        url="https://batmanbot.store/api/reseller/orders",
        status_code=402,
        json={"error": "insufficient balance"},
    )

    client = StoreBatClient("test-key")
    try:
        with pytest.raises(StoreBatLowBalanceError):
            await fulfill_order(session, order, client)
    finally:
        await client.aclose()

    assert order.status == OrderStatus.PAID_AWAITING_FULFILLMENT
    assert order.last_error

    # Retry after top-up
    httpx_mock.add_response(
        method="POST",
        url="https://batmanbot.store/api/reseller/quote",
        json={"unit_price": 4.0, "total": 4.0},
    )
    httpx_mock.add_response(
        method="POST",
        url="https://batmanbot.store/api/reseller/orders",
        json={
            "order_id": "SB-OK",
            "status": "delivered",
            "delivery": ["acc:ok"],
            "cost": 4.0,
        },
    )
    client = StoreBatClient("test-key")
    try:
        creds = await fulfill_order(session, order, client)
    finally:
        await client.aclose()
    assert creds == ["acc:ok"]
    assert order.status == OrderStatus.DELIVERED
    assert order.delivery_payload.startswith("enc:")


@pytest.mark.asyncio
async def test_margin_check_blocks_underpriced_storebat(
    session: AsyncSession,
    httpx_mock: HTTPXMock,
) -> None:
    product = Product(
        storebat_id=77,
        name="Thin Margin",
        price=3.0,
        stock=1,
        source=ProductSource.STOREBAT,
        delivery_type=DeliveryType.API,
        visible=True,
    )
    session.add(product)
    await session.flush()
    order = Order(
        user_id=3,
        product_id=product.id,
        quantity=1,
        unit_price=3.0,
        total=3.0,
        status=OrderStatus.PAID_AWAITING_FULFILLMENT,
        idempotency_key=str(uuid.uuid4()),
    )
    session.add(order)
    await session.flush()
    order.product = product

    httpx_mock.add_response(
        method="POST",
        url="https://batmanbot.store/api/reseller/quote",
        json={"unit_price": 5.0, "total": 5.0},
    )
    client = StoreBatClient("test-key")
    try:
        with pytest.raises(MarginError):
            await fulfill_order(session, order, client)
    finally:
        await client.aclose()
    assert order.status == OrderStatus.PAID_AWAITING_FULFILLMENT
    assert httpx_mock.get_request(
        url="https://batmanbot.store/api/reseller/orders"
    ) is None


@pytest.mark.asyncio
async def test_double_approve_is_idempotent(
    session: AsyncSession,
    httpx_mock: HTTPXMock,
) -> None:
    product = Product(
        storebat_id=88,
        name="Once",
        price=9.0,
        stock=2,
        source=ProductSource.STOREBAT,
        delivery_type=DeliveryType.API,
        visible=True,
    )
    session.add(product)
    await session.flush()
    order = Order(
        user_id=4,
        product_id=product.id,
        quantity=1,
        unit_price=9.0,
        total=9.0,
        status=OrderStatus.SHAM_PENDING_REVIEW,
        idempotency_key=str(uuid.uuid4()),
    )
    session.add(order)
    await session.flush()
    order.product = product

    httpx_mock.add_response(
        method="POST",
        url="https://batmanbot.store/api/reseller/quote",
        json={"total": 2.0, "unit_price": 2.0},
    )
    httpx_mock.add_response(
        method="POST",
        url="https://batmanbot.store/api/reseller/orders",
        json={
            "order_id": "SB-1",
            "status": "delivered",
            "delivery": ["x:y"],
            "cost": 2.0,
        },
    )

    client = StoreBatClient("test-key")
    try:
        first = await fulfill_order(session, order, client)
        second = await fulfill_order(session, order, client)
    finally:
        await client.aclose()

    assert first == ["x:y"]
    assert second == ["x:y"]
    # quote+order once only — second call short-circuits on DELIVERED
    assert len(httpx_mock.get_requests()) == 2


@pytest.mark.asyncio
async def test_race_last_stock_unit(file_db: async_sessionmaker) -> None:
    async with file_db() as session:
        product = Product(
            name="Last One",
            price=2.0,
            stock=0,
            source=ProductSource.CUSTOM,
            delivery_type=DeliveryType.STOCK,
            visible=True,
        )
        session.add(product)
        await session.flush()
        await add_stock_lines(session, product.id, ["only-credential"])
        await session.commit()
        pid = product.id

    async def buy(uid: int) -> tuple[str | None, str | None]:
        async with file_db() as session:
            product = await get_product(session, pid)
            assert product is not None
            order = Order(
                user_id=uid,
                product_id=pid,
                quantity=1,
                unit_price=2.0,
                total=2.0,
                status=OrderStatus.AWAITING_PAYMENT,
                idempotency_key=str(uuid.uuid4()),
            )
            session.add(order)
            await session.flush()
            order.product = product
            try:
                creds = await fulfill_order(session, order, client=None)
                await session.commit()
                return creds[0], None
            except Exception as exc:
                await session.rollback()
                return None, str(exc)

    results = await asyncio.gather(buy(101), buy(102))
    winners = [cred for cred, _err in results if cred is not None]
    assert len(winners) == 1, results
    assert winners[0] == "only-credential"

    async with file_db() as session:
        rows = list((await session.execute(select(StockItem))).scalars().all())
        used = [r for r in rows if r.used]
        assert len(used) == 1
        assert decrypt_text(used[0].content) == "only-credential"


def test_credentials_encrypted_at_rest() -> None:
    token = encrypt_text("user:secret")
    assert token.startswith("enc:")
    assert "secret" not in token
    assert decrypt_text(token) == "user:secret"
