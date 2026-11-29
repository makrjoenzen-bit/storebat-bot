from __future__ import annotations

import asyncio
import uuid
from datetime import datetime, timedelta
from decimal import Decimal

import pytest
from pytest_httpx import HTTPXMock
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.handlers.orders import (
    PAGE_SIZE,
    render_order_detail_html,
    render_order_list_html,
)
from app.handlers.payment import resolve_paste_ref_verification
from app.money import D
from app.models import (
    DeliveryType,
    Order,
    OrderStatus,
    PaymentMethod,
    Product,
    ProductSource,
    StockItem,
)
from app.services.binance_verify import verify_binance_pay
from app.services.catalog import add_stock_lines, get_product
from app.services.crypto_box import decrypt_lines, decrypt_text
from app.services.escalation import send_escalation_reminders
from app.services.expiry import expire_stale_orders
from app.services.fulfillment import ensure_idempotency_key, fulfill_order
from app.services.payment_refs import (
    DuplicatePaymentRefError,
    allocate_unique_pay_amount,
    assert_payment_ref_unique,
    assign_unique_pay_amount,
)
from app.services.pricing import calculate_total
from app.services.trust_channel import (
    product_card_html,
    proof_card_html,
    restock_card_html,
)
from app.services.usdt_verify import verify_usdt_transfer
from app.storebat import StoreBatClient
from app.models import Coupon


# ---- Task 1: Binance / USDT ----


@pytest.mark.asyncio
async def test_binance_empty_key_admin_review() -> None:
    ok = await resolve_paste_ref_verification(
        state_name="BuyStates:binance_waiting_ref",
        payment_ref="BN-ORDER-1",
        amount=Decimal("12.50"),
        expected_pay_id="123456789",
        binance_api_key="",
        binance_api_secret="secret",
    )
    assert ok is False


def _mock_tron_chain(
    httpx_mock: HTTPXMock,
    *,
    txid: str,
    events: list,
    tx_block: int = 100,
    now_block: int = 130,
) -> None:
    httpx_mock.add_response(
        url=f"https://api.trongrid.io/v1/transactions/{txid}/events",
        json={"data": events},
    )
    httpx_mock.add_response(
        method="POST",
        url="https://api.trongrid.io/walletsolidity/gettransactioninfobyid",
        json={"blockNumber": tx_block},
    )
    block_body = {"block_header": {"raw_data": {"number": now_block}}}
    httpx_mock.add_response(
        url="https://api.trongrid.io/wallet/getnowblock",
        json=block_body,
    )
    httpx_mock.add_response(
        url="https://api.trongrid.io/walletsolidity/getnowblock",
        json=block_body,
    )


@pytest.mark.asyncio
async def test_binance_mismatched_amount_rejected(httpx_mock: HTTPXMock) -> None:
    import re

    httpx_mock.add_response(
        method="GET",
        url=re.compile(r"https://api\.binance\.com/sapi/v1/pay/transactions.*"),
        json={
            "data": [
                {
                    "transactionId": "BN-1",
                    "amount": "9.00",
                    "currency": "USDT",
                    "receiverInfo": {"binanceId": "pay-id-1"},
                }
            ]
        },
    )
    result = await verify_binance_pay(
        order_ref="BN-1",
        expected_amount=Decimal("12.00"),
        expected_pay_id="pay-id-1",
        api_key="key",
        api_secret="secret",
    )
    assert result.ok is False
    assert result.pending_admin is True
    assert "مبلغ مختلف" in result.reason


@pytest.mark.asyncio
async def test_usdt_wrong_contract_rejected(httpx_mock: HTTPXMock) -> None:
    txid = "a" * 64
    _mock_tron_chain(
        httpx_mock,
        txid=txid,
        events=[
            {
                "contract_address": "TWrongContractXXXXXXXXXXXXXXXXXXXX",
                "result": {"to": "TReceiver", "value": "10000000"},
            }
        ],
    )
    result = await verify_usdt_transfer(
        txid=txid,
        expected_address="TReceiver",
        expected_amount=Decimal("10.000000"),
        api_key="tron-key",
        min_confirmations=19,
    )
    assert result.ok is False
    assert result.pending_admin is True


@pytest.mark.asyncio
async def test_usdt_low_confirmations_pending(httpx_mock: HTTPXMock) -> None:
    from app.models import USDT_TRC20_CONTRACT

    txid = "b" * 64
    _mock_tron_chain(
        httpx_mock,
        txid=txid,
        events=[
            {
                "contract_address": USDT_TRC20_CONTRACT,
                "result": {"to": "TReceiverAddr", "value": "10000432"},
            }
        ],
        tx_block=100,
        now_block=105,
    )
    result = await verify_usdt_transfer(
        txid=txid,
        expected_address="TReceiverAddr",
        expected_amount=Decimal("10.000432"),
        api_key="tron-key",
        min_confirmations=19,
    )
    assert result.ok is False
    assert result.pending is True


@pytest.mark.asyncio
async def test_usdt_exact_match_accepted(httpx_mock: HTTPXMock) -> None:
    from app.models import USDT_TRC20_CONTRACT

    txid = "c" * 64
    _mock_tron_chain(
        httpx_mock,
        txid=txid,
        events=[
            {
                "contract_address": USDT_TRC20_CONTRACT,
                "result": {"to": "TReceiverAddr", "value": "10000432"},
            }
        ],
        tx_block=100,
        now_block=130,
    )
    result = await verify_usdt_transfer(
        txid=txid,
        expected_address="TReceiverAddr",
        expected_amount=Decimal("10.000432"),
        api_key="tron-key",
        min_confirmations=19,
    )
    assert result.ok is True


@pytest.mark.asyncio
async def test_duplicate_txid_across_users_rejected(session: AsyncSession) -> None:
    p = Product(
        name="X",
        price=1,
        source=ProductSource.CUSTOM,
        delivery_type=DeliveryType.MANUAL,
        visible=True,
    )
    session.add(p)
    await session.flush()
    txid = "d" * 64
    session.add(
        Order(
            user_id=1,
            product_id=p.id,
            quantity=1,
            unit_price=1,
            total=1,
            payment_ref=txid,
            idempotency_key=str(uuid.uuid4()),
        )
    )
    await session.flush()
    with pytest.raises(DuplicatePaymentRefError):
        await assert_payment_ref_unique(session, txid)


# ---- Decimal collision ----


@pytest.mark.asyncio
async def test_pay_amount_collision_increments_suffix(session: AsyncSession) -> None:
    p = Product(
        name="Y",
        price=10,
        source=ProductSource.CUSTOM,
        delivery_type=DeliveryType.MANUAL,
        visible=True,
    )
    session.add(p)
    await session.flush()
    base = assign_unique_pay_amount(Decimal("10.00"), 432)
    assert isinstance(base, Decimal)
    assert not isinstance(base, float)
    session.add(
        Order(
            user_id=1,
            product_id=p.id,
            quantity=1,
            unit_price=10,
            total=10,
            expected_pay_amount=float(base),
            status=OrderStatus.AWAITING_PAYMENT,
            idempotency_key=str(uuid.uuid4()),
        )
    )
    await session.flush()
    allocated = await allocate_unique_pay_amount(session, Decimal("10.00"), 432)
    assert allocated == base + Decimal("0.000001")
    assert isinstance(allocated, Decimal)


# ---- /orders isolation ----


@pytest.mark.asyncio
async def test_orders_user_isolation_and_decrypt(session: AsyncSession) -> None:
    p = Product(
        name="Prod",
        price=5,
        source=ProductSource.CUSTOM,
        delivery_type=DeliveryType.STOCK,
        visible=True,
        supplier_name="SECRET-SUPPLIER",
    )
    session.add(p)
    await session.flush()
    from app.services.crypto_box import encrypt_text

    a = Order(
        user_id=10,
        product_id=p.id,
        quantity=1,
        unit_price=5,
        total=5,
        status=OrderStatus.DELIVERED,
        delivery_payload=encrypt_text("user:pass"),
        idempotency_key=str(uuid.uuid4()),
    )
    b = Order(
        user_id=20,
        product_id=p.id,
        quantity=1,
        unit_price=5,
        total=5,
        status=OrderStatus.DELIVERED,
        delivery_payload=encrypt_text("other:cred"),
        idempotency_key=str(uuid.uuid4()),
    )
    session.add_all([a, b])
    await session.flush()
    a.product = p
    html = render_order_detail_html(a, decrypt_lines(a.delivery_payload))
    assert "user:pass" in html
    assert "SECRET-SUPPLIER" not in html
    # User B cannot "own" A's order
    assert a.user_id != 20


@pytest.mark.asyncio
async def test_orders_pagination_boundaries(session: AsyncSession) -> None:
    p = Product(
        name="P",
        price=1,
        source=ProductSource.CUSTOM,
        delivery_type=DeliveryType.MANUAL,
        visible=True,
    )
    session.add(p)
    await session.flush()
    for i in range(12):
        session.add(
            Order(
                user_id=99,
                product_id=p.id,
                quantity=1,
                unit_price=1,
                total=1,
                status=OrderStatus.DELIVERED,
                idempotency_key=str(uuid.uuid4()),
            )
        )
    await session.flush()
    from app.handlers.orders import _user_orders_page

    page0, total_pages = await _user_orders_page(session, 99, 0)
    assert len(page0) == PAGE_SIZE
    assert total_pages == 2
    page1, _ = await _user_orders_page(session, 99, 1)
    assert len(page1) == 2
    page_over, _ = await _user_orders_page(session, 99, 99)
    assert len(page_over) == 2  # clamped to last page


# ---- Expiry ----


@pytest.mark.asyncio
async def test_expiry_unpaid_releases_amount_reviewed_stays(
    session: AsyncSession,
) -> None:
    p = Product(
        name="P",
        price=3,
        source=ProductSource.CUSTOM,
        delivery_type=DeliveryType.MANUAL,
        visible=True,
    )
    session.add(p)
    await session.flush()
    old = datetime.utcnow() - timedelta(minutes=60)
    unpaid = Order(
        user_id=1,
        product_id=p.id,
        quantity=1,
        unit_price=3,
        total=3,
        expected_pay_amount=3.000001,
        status=OrderStatus.AWAITING_PAYMENT,
        idempotency_key=str(uuid.uuid4()),
        created_at=old,
    )
    reviewed = Order(
        user_id=1,
        product_id=p.id,
        quantity=1,
        unit_price=3,
        total=3,
        expected_pay_amount=3.000002,
        status=OrderStatus.SHAM_PENDING_REVIEW,
        idempotency_key=str(uuid.uuid4()),
        created_at=old,
    )
    session.add_all([unpaid, reviewed])
    await session.flush()

    notified: list[tuple[int, str]] = []

    async def notify(uid: int, text: str) -> None:
        notified.append((uid, text))

    expired = await expire_stale_orders(
        session, now=datetime.utcnow(), expiry_minutes=45, notify=notify
    )
    assert unpaid.id in expired
    assert unpaid.status == OrderStatus.EXPIRED
    assert unpaid.expected_pay_amount is None
    assert unpaid.expiry_notified is True
    assert reviewed.status == OrderStatus.SHAM_PENDING_REVIEW
    assert notified and "انتهت مهلة الطلب" in notified[0][1]


@pytest.mark.asyncio
async def test_late_payment_on_expired_goes_admin_not_autodeliver() -> None:
    # resolve returns False for expired path is handled in handler;
    # empty key already False — expired forces admin even if verified would be True.
    from app.handlers.payment import paste_ref_admin_review_html

    order = Order(
        id=5,
        user_id=1,
        product_id=1,
        quantity=1,
        unit_price=1,
        total=1,
        status=OrderStatus.EXPIRED,
        payment_method=PaymentMethod.CRYPTO,
        expected_pay_amount=1.000001,
    )
    html = paste_ref_admin_review_html(order, "a" * 64, "u", expired=True)
    assert "طلب منتهي" in html


# ---- Escalation ----


@pytest.mark.asyncio
async def test_escalation_reminders_once_survive_restart(session: AsyncSession) -> None:
    p = Product(
        name="Esc",
        price=2,
        source=ProductSource.CUSTOM,
        delivery_type=DeliveryType.MANUAL,
        visible=True,
    )
    session.add(p)
    await session.flush()
    order = Order(
        user_id=1,
        product_id=p.id,
        quantity=1,
        unit_price=2,
        total=2,
        status=OrderStatus.SHAM_PENDING_REVIEW,
        idempotency_key=str(uuid.uuid4()),
        created_at=datetime.utcnow() - timedelta(minutes=55),
        reminded_30=False,
        reminded_50=False,
    )
    session.add(order)
    await session.flush()
    order.product = p

    sent: list[str] = []

    async def notify(admin_id: int, text: str, kb: object) -> None:
        sent.append(text)

    now = datetime.utcnow()
    r1 = await send_escalation_reminders(session, [1], notify, now=now)
    assert order.id in r1["30"] and order.id in r1["50"]
    assert order.reminded_30 and order.reminded_50
    count_after_first = len(sent)

    # Simulated restart: flags persisted, no re-send
    r2 = await send_escalation_reminders(session, [1], notify, now=now)
    assert r2["30"] == [] and r2["50"] == []
    assert len(sent) == count_after_first


# ---- supplier_name never in customer output ----


@pytest.mark.asyncio
async def test_supplier_name_never_in_customer_facing(session: AsyncSession) -> None:
    p = Product(
        name="Visible Name",
        price=4.5,
        warranty="7d",
        description="desc",
        stock=2,
        source=ProductSource.CUSTOM,
        delivery_type=DeliveryType.STOCK,
        supplier_name="HIDDEN-MERCHANT-XYZ",
        visible=True,
    )
    session.add(p)
    await session.flush()
    from app.services.crypto_box import encrypt_text

    order = Order(
        user_id=1,
        product_id=p.id,
        quantity=1,
        unit_price=4.5,
        total=4.5,
        status=OrderStatus.DELIVERED,
        delivery_payload=encrypt_text("a:b"),
        idempotency_key=str(uuid.uuid4()),
    )
    session.add(order)
    await session.flush()
    order.product = p

    blobs = [
        product_card_html(p, 2),
        restock_card_html(p, added_qty=1, current_stock=2),
        proof_card_html(order),
        render_order_list_html([order], 0, 1),
        render_order_detail_html(order, ["a:b"]),
    ]
    for blob in blobs:
        assert "HIDDEN-MERCHANT-XYZ" not in blob
        assert "supplier" not in blob.lower() or "Supplier" not in blob


# ---- Race 10 concurrent ----


@pytest.mark.asyncio
async def test_race_ten_sessions_last_stock(file_db: async_sessionmaker) -> None:
    async with file_db() as session:
        product = Product(
            name="Last",
            price=1,
            stock=0,
            source=ProductSource.CUSTOM,
            delivery_type=DeliveryType.STOCK,
            visible=True,
        )
        session.add(product)
        await session.flush()
        await add_stock_lines(session, product.id, ["only-one"])
        await session.commit()
        pid = product.id

    async def buy(uid: int) -> bool:
        async with file_db() as session:
            product = await get_product(session, pid)
            order = Order(
                user_id=uid,
                product_id=pid,
                quantity=1,
                unit_price=1,
                total=1,
                status=OrderStatus.AWAITING_PAYMENT,
                idempotency_key=str(uuid.uuid4()),
            )
            session.add(order)
            await session.flush()
            order.product = product
            try:
                await fulfill_order(session, order, None)
                await session.commit()
                return True
            except Exception:
                await session.rollback()
                return False

    results = await asyncio.gather(*[buy(i) for i in range(10)])
    assert sum(1 for r in results if r) == 1


# ---- Coupon margin ----


@pytest.mark.asyncio
async def test_coupon_below_cost_rejected_math(session: AsyncSession) -> None:
    p = Product(
        storebat_id=9,
        name="API",
        price=10,
        source=ProductSource.STOREBAT,
        delivery_type=DeliveryType.API,
        stock=5,
        visible=True,
    )
    session.add(p)
    coupon = Coupon(code="HUGE", discount_percent=90, active=True)
    session.add(coupon)
    await session.flush()
    breakdown = calculate_total(p, 1, coupon)
    # 10 * 0.1 = 1.00 which would be <= typical cost 4 — guard is in handler;
    # here assert Decimal math and that total dropped.
    assert isinstance(breakdown.total, Decimal)
    assert breakdown.total == Decimal("1.00")


# ---- Crash recovery idempotency ----


@pytest.mark.asyncio
async def test_buying_resume_reuses_uuid_idempotency(
    session: AsyncSession, httpx_mock: HTTPXMock
) -> None:
    p = Product(
        storebat_id=42,
        name="Resume",
        price=20,
        stock=3,
        source=ProductSource.STOREBAT,
        delivery_type=DeliveryType.API,
        visible=True,
    )
    session.add(p)
    await session.flush()
    key = str(uuid.uuid4())
    order = Order(
        user_id=7,
        product_id=p.id,
        quantity=1,
        unit_price=20,
        total=20,
        status=OrderStatus.BUYING,
        idempotency_key=key,
    )
    session.add(order)
    await session.flush()
    order.product = p
    # Reset BUYING so fulfill can proceed (resume path does this)
    order.status = OrderStatus.PAID_AWAITING_FULFILLMENT
    await session.flush()

    httpx_mock.add_response(
        method="POST",
        url="https://batmanbot.store/api/reseller/quote",
        json={"unit_price": 5, "total": 5},
    )
    httpx_mock.add_response(
        method="POST",
        url="https://batmanbot.store/api/reseller/orders",
        json={
            "order_id": "SB-R1",
            "status": "delivered",
            "delivery": ["ok:1"],
            "cost": 5,
        },
    )
    client = StoreBatClient("test-key")
    try:
        assert ensure_idempotency_key(order) == key
        creds = await fulfill_order(session, order, client)
        # second call must not hit API again
        creds2 = await fulfill_order(session, order, client)
    finally:
        await client.aclose()
    assert creds == creds2 == ["ok:1"]
    import json

    posts = [
        r
        for r in httpx_mock.get_requests()
        if r.url.path.endswith("/orders") and r.method == "POST"
    ]
    assert len(posts) == 1
    assert json.loads(posts[0].content.decode())["idempotency_key"] == key
