from __future__ import annotations

import logging
import re
import uuid
from datetime import datetime, timedelta
from decimal import Decimal
from pathlib import Path

import pytest
from pytest_httpx import HTTPXMock
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.logging_setup import SecretMaskFilter
from app.models import (
    USDT_TRC20_CONTRACT,
    Coupon,
    DeliveryType,
    Order,
    OrderStatus,
    Product,
    ProductSource,
    UserProfile,
)
from app.money import D
from app.services.backup import create_backup
from app.services.binance_verify import verify_binance_pay
from app.services.broadcast import BroadcastResult, run_broadcast
from app.services.coupons import CouponError, validate_coupon_for_user
from app.services.fulfillment import PartialDelivery, fulfill_order
from app.services.payment_refs import PayAmountCapExceeded, allocate_unique_pay_amount
from app.services.selfcheck import CheckItem, format_selfcheck, run_selfcheck
from app.services.state_machine import IllegalTransition, can_transition, transition
from app.services.usdt_verify import verify_usdt_transfer
from app.storebat import StoreBatClient
from app.models import OrderStatus as OS


def _tron(httpx_mock, txid, events, tx_block=100, now_block=130):
    httpx_mock.add_response(
        url=f"https://api.trongrid.io/v1/transactions/{txid}/events",
        json={"data": events},
    )
    httpx_mock.add_response(
        method="POST",
        url="https://api.trongrid.io/walletsolidity/gettransactioninfobyid",
        json={"blockNumber": tx_block},
    )
    body = {"block_header": {"raw_data": {"number": now_block}}}
    httpx_mock.add_response(url="https://api.trongrid.io/wallet/getnowblock", json=body)
    httpx_mock.add_response(
        url="https://api.trongrid.io/walletsolidity/getnowblock", json=body
    )


# ---- Binance ----


@pytest.mark.asyncio
async def test_binance_match_auto(httpx_mock: HTTPXMock) -> None:
    httpx_mock.add_response(
        method="GET",
        url=re.compile(r"https://api\.binance\.com/sapi/v1/pay/transactions.*"),
        json={
            "data": [
                {
                    "transactionId": "TX-OK-1",
                    "amount": "12.50",
                    "currency": "USDT",
                    "receiverInfo": {"binanceId": "pay-99"},
                }
            ]
        },
    )
    r = await verify_binance_pay(
        order_ref="TX-OK-1",
        expected_amount=Decimal("12.50"),
        expected_pay_id="pay-99",
        api_key="k",
        api_secret="s",
    )
    assert r.ok is True


@pytest.mark.asyncio
async def test_binance_empty_secret_admin() -> None:
    r = await verify_binance_pay(
        order_ref="X",
        expected_amount=Decimal("1"),
        expected_pay_id="p",
        api_key="k",
        api_secret="",
    )
    assert r.ok is False and r.pending_admin


# ---- USDT under/over + unknown confirmations ----


@pytest.mark.asyncio
async def test_usdt_underpay_admin_tagged(httpx_mock: HTTPXMock) -> None:
    txid = "e" * 64
    _tron(
        httpx_mock,
        txid,
        [
            {
                "contract_address": USDT_TRC20_CONTRACT,
                "result": {"to": "TRecv", "value": "9800000"},  # 9.8 vs 10
            }
        ],
    )
    r = await verify_usdt_transfer(
        txid=txid,
        expected_address="TRecv",
        expected_amount=Decimal("10"),
        api_key="k",
        underpay_tolerance="0.02",
    )
    assert r.ok is False and r.pending_admin
    assert r.amount_tag == "⚠️ مبلغ مختلف"


@pytest.mark.asyncio
async def test_usdt_unknown_confirmations_admin(httpx_mock: HTTPXMock) -> None:
    txid = "f" * 64
    httpx_mock.add_response(
        url=f"https://api.trongrid.io/v1/transactions/{txid}/events",
        json={
            "data": [
                {
                    "contract_address": USDT_TRC20_CONTRACT,
                    "result": {"to": "TRecv", "value": "10000000"},
                }
            ]
        },
    )
    httpx_mock.add_response(
        method="POST",
        url="https://api.trongrid.io/walletsolidity/gettransactioninfobyid",
        json={},  # empty => fallback
    )
    httpx_mock.add_response(
        method="POST",
        url="https://api.trongrid.io/wallet/gettransactioninfobyid",
        json={"foo": 1},  # no blockNumber / confirmations
    )
    httpx_mock.add_response(
        url="https://api.trongrid.io/wallet/getnowblock",
        json={"block_header": {"raw_data": {}}},
    )
    httpx_mock.add_response(
        url="https://api.trongrid.io/walletsolidity/getnowblock",
        json={"block_header": {"raw_data": {}}},
    )
    r = await verify_usdt_transfer(
        txid=txid,
        expected_address="TRecv",
        expected_amount=Decimal("10"),
        api_key="k",
    )
    assert r.ok is False and r.pending_admin


# ---- Pay amount cap ----


@pytest.mark.asyncio
async def test_pay_amount_suffix_cap(session: AsyncSession) -> None:
    # order_id % 1e6 / 1e6 already exceeds 0.05 USD hard cap
    with pytest.raises(PayAmountCapExceeded):
        await allocate_unique_pay_amount(session, Decimal("10.00"), 100_000)


# ---- State machine ----


def test_state_machine_illegal_and_idempotent() -> None:
    assert can_transition(OS.DELIVERED, OS.BUYING) is False
    with pytest.raises(IllegalTransition):
        transition(OS.DELIVERED, OS.BUYING)
    assert transition(OS.SHAM_PENDING_REVIEW, OS.SHAM_PENDING_REVIEW) == OS.SHAM_PENDING_REVIEW
    assert transition(OS.AWAITING_PAYMENT, OS.PAID_AWAITING_FULFILLMENT) == OS.PAID_AWAITING_FULFILLMENT


# ---- Partial delivery ----


@pytest.mark.asyncio
async def test_partial_delivery_storebat(
    session: AsyncSession, httpx_mock: HTTPXMock
) -> None:
    p = Product(
        storebat_id=77,
        name="Partial",
        price=30,
        stock=5,
        source=ProductSource.STOREBAT,
        delivery_type=DeliveryType.API,
        visible=True,
    )
    session.add(p)
    await session.flush()
    order = Order(
        user_id=1,
        product_id=p.id,
        quantity=3,
        unit_price=10,
        total=30,
        status=OrderStatus.PAID_AWAITING_FULFILLMENT,
        idempotency_key=str(uuid.uuid4()),
    )
    session.add(order)
    await session.flush()
    order.product = p
    httpx_mock.add_response(
        method="POST",
        url="https://batmanbot.store/api/reseller/quote",
        json={"unit_price": 5, "total": 15},
    )
    httpx_mock.add_response(
        method="POST",
        url="https://batmanbot.store/api/reseller/orders",
        json={
            "order_id": "SB-P",
            "status": "delivered",
            "delivery": ["a:1", "b:2"],  # only 2 of 3
            "cost": 15,
        },
    )
    client = StoreBatClient("test-key")
    try:
        with pytest.raises(PartialDelivery) as exc:
            await fulfill_order(session, order, client)
    finally:
        await client.aclose()
    assert len(exc.value.credentials) == 2
    assert exc.value.missing == 1
    assert order.status == OrderStatus.PAID_AWAITING_FULFILLMENT
    assert order.delivered_qty == 2


# ---- Coupon limits ----


@pytest.mark.asyncio
async def test_coupon_limits(session: AsyncSession) -> None:
    coupon = Coupon(
        code="LIM",
        discount_percent=10,
        max_uses=1,
        uses=1,
        per_user_limit=1,
        min_order=50,
        expires_at=datetime.utcnow() - timedelta(days=1),
        active=True,
    )
    session.add(coupon)
    await session.flush()
    with pytest.raises(CouponError):
        await validate_coupon_for_user(
            session, coupon, user_id=1, subtotal=Decimal("10")
        )


# ---- Rate limit / ban ----


@pytest.mark.asyncio
async def test_ban_flag(session: AsyncSession) -> None:
    session.add(UserProfile(telegram_id=42, is_banned=True, language="ar"))
    await session.flush()
    p = await session.get(UserProfile, 42)
    assert p is not None and p.is_banned is True


@pytest.mark.asyncio
async def test_broadcast_skips_blocked() -> None:
    async def send(uid: int) -> bool:
        return uid != 2  # user 2 blocked

    result = await run_broadcast([1, 2, 3], send, throttle_s=0)
    assert isinstance(result, BroadcastResult)
    assert result.sent == 2
    assert result.skipped_blocked == 1


# ---- Backup ----


@pytest.mark.asyncio
async def test_backup_restorable(tmp_path, monkeypatch) -> None:
    import aiosqlite
    from app.config import get_settings

    db = tmp_path / "store.db"
    async with aiosqlite.connect(db.as_posix()) as conn:
        await conn.execute("CREATE TABLE t (id INTEGER PRIMARY KEY, v TEXT)")
        await conn.execute("INSERT INTO t(v) VALUES ('hello')")
        await conn.commit()

    monkeypatch.setenv("DATABASE_URL", f"sqlite+aiosqlite:///{db.as_posix()}")
    get_settings.cache_clear()
    dest = tmp_path / "backups"
    path = await create_backup(dest_dir=dest, keep=3)
    assert path is not None and path.exists()
    async with aiosqlite.connect(path.as_posix()) as conn:
        row = await (await conn.execute("SELECT v FROM t")).fetchone()
        assert row[0] == "hello"
    get_settings.cache_clear()


# ---- Selfcheck ----


@pytest.mark.asyncio
async def test_selfcheck_reports(session: AsyncSession, httpx_mock: HTTPXMock) -> None:
    httpx_mock.add_response(
        url="https://api.trongrid.io/wallet/getnowblock",
        json={"block_header": {"raw_data": {"number": 1}}},
    )
    httpx_mock.add_response(
        url=re.compile(r"https://batmanbot\.store/api/reseller/.*"),
        json=[],
        status_code=401,
    )
    items = await run_selfcheck(session, bot=None)
    assert any(isinstance(i, CheckItem) for i in items)
    text = format_selfcheck(items)
    assert "فحص النظام" in text
    assert "FERNET_KEY" in text


# ---- Log masking ----


def test_log_masking_tokens() -> None:
    filt = SecretMaskFilter()
    record = logging.LogRecord(
        name="t",
        level=logging.INFO,
        pathname=__file__,
        lineno=1,
        msg="bot_token=1234567890:AAHxxxxxxxxxxxxxxxxxxxxxxx delivery enc:abcXYZ==",
        args=(),
        exc_info=None,
    )
    assert filt.filter(record) is True
    assert "AAH" not in record.getMessage()
    assert "***" in record.getMessage()


# ---- Margin guard blocks ----


@pytest.mark.asyncio
async def test_margin_guard_blocks(
    session: AsyncSession, httpx_mock: HTTPXMock
) -> None:
    from app.services.fulfillment import MarginError

    p = Product(
        storebat_id=88,
        name="Thin",
        price=5,
        stock=2,
        source=ProductSource.STOREBAT,
        delivery_type=DeliveryType.API,
        visible=True,
    )
    session.add(p)
    await session.flush()
    order = Order(
        user_id=1,
        product_id=p.id,
        quantity=1,
        unit_price=5,
        total=5,
        status=OrderStatus.PAID_AWAITING_FULFILLMENT,
        idempotency_key=str(uuid.uuid4()),
    )
    session.add(order)
    await session.flush()
    order.product = p
    httpx_mock.add_response(
        method="POST",
        url="https://batmanbot.store/api/reseller/quote",
        json={"unit_price": 6, "total": 6},
    )
    client = StoreBatClient("test-key")
    try:
        with pytest.raises(MarginError):
            await fulfill_order(session, order, client)
    finally:
        await client.aclose()
    assert order.status == OrderStatus.PAID_AWAITING_FULFILLMENT
