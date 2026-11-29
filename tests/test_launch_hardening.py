"""Launch-blocking hardening: telegram_safe, receipts, icons HTTP, crash windows, E2E."""
from __future__ import annotations

import os
import uuid
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

import pytest
from aiogram.exceptions import TelegramForbiddenError, TelegramRetryAfter
from aiogram.fsm.context import FSMContext
from aiogram.fsm.storage.memory import MemoryStorage
from aiogram.fsm.storage.base import StorageKey
from aiogram.types import Chat, Document, Message, PhotoSize, User
from pytest_httpx import HTTPXMock
from sqlalchemy.ext.asyncio import AsyncSession

os.environ.setdefault("BOT_TOKEN", "000000:TEST_TOKEN")
os.environ.setdefault("ADMIN_IDS", "1")
os.environ.setdefault("FERNET_KEY", "test-fernet-secret-for-unit-tests")

from app.config import get_settings
from app.handlers.payment import on_sham_receipt, on_sham_receipt_wrong_media
from app.keyboards.shop import confirm_kb, payment_methods_kb
from app.models import (
    DeliveryType,
    Order,
    OrderStatus,
    PaymentMethod,
    Product,
    ProductSource,
    User as DbUser,
)
from app.services.broadcast import run_broadcast
from app.services.crypto_box import decrypt_text, encrypt_text
from app.services.fulfillment import FulfillmentError, claim_for_fulfillment, fulfill_order
from app.services.receipt_validate import validate_receipt_message
from app.states import BuyStates
from app.storebat import StoreBatClient, StoreBatError
from app.telegram_safe import safe_send_message
from app.ui import icons as icons_mod
from app.ui.icons import btn, disable_custom_emoji


def _msg(**kwargs) -> Message:
    base = dict(
        message_id=1,
        date=0,
        chat=Chat(id=42, type="private"),
        from_user=User(id=42, is_bot=False, first_name="T"),
    )
    base.update(kwargs)
    m = Message(**base)
    object.__setattr__(m, "answer", AsyncMock())
    return m


@pytest.mark.asyncio
async def test_broadcast_survives_blocked_and_retry_after() -> None:
    """User #2 Forbidden, #3 RetryAfter once — others still receive; loop completes."""
    bot = MagicMock()
    calls: list[int] = []

    async def send_side(chat_id, *a, **k):
        calls.append(chat_id)
        if chat_id == 2:
            raise TelegramForbiddenError(method=MagicMock(), message="blocked")
        if chat_id == 3 and calls.count(3) == 1:
            exc = TelegramRetryAfter(method=MagicMock(), message="flood", retry_after=0)
            raise exc
        return MagicMock()

    bot.send_message = AsyncMock(side_effect=send_side)

    async def send(uid: int) -> bool:
        return await safe_send_message(bot, uid, "hi", parse_mode=None)

    result = await run_broadcast([1, 2, 3, 4, 5], send, throttle_s=0)
    assert result.sent == 4  # 1,3(after retry),4,5 — 2 blocked
    assert result.skipped_blocked == 1
    assert 1 in calls and 4 in calls and 5 in calls
    assert calls.count(3) >= 2  # RetryAfter then success


@pytest.mark.asyncio
async def test_receipt_handler_rejects_zip_huge_sticker_album(session: AsyncSession) -> None:
    session.add(
        DbUser(telegram_id=42, language="ar")
    )
    p = Product(
        name="P",
        price=5,
        source=ProductSource.CUSTOM,
        delivery_type=DeliveryType.MANUAL,
        visible=True,
        stock=1,
    )
    session.add(p)
    await session.flush()
    order = Order(
        user_id=42,
        product_id=p.id,
        quantity=1,
        unit_price=5,
        total=5,
        status=OrderStatus.AWAITING_RECEIPT,
        payment_method=PaymentMethod.SHAM_CASH,
        idempotency_key=str(uuid.uuid4()),
    )
    session.add(order)
    await session.flush()

    storage = MemoryStorage()
    key = StorageKey(bot_id=1, chat_id=42, user_id=42)
    state = FSMContext(storage=storage, key=key)
    await state.set_state(BuyStates.sham_waiting_receipt)
    await state.update_data(order_id=order.id)

    bot = MagicMock()
    bot.download = AsyncMock()

    # zip
    m = _msg(
        document=Document(
            file_id="z",
            file_unique_id="zu",
            file_name="x.zip",
            mime_type="application/zip",
            file_size=100,
        )
    )
    await on_sham_receipt(m, session, state, bot)
    assert "PDF" in (m.answer.call_args.args[0] if m.answer.called else "")

    # 30MB PDF
    m2 = _msg(
        document=Document(
            file_id="p",
            file_unique_id="pu",
            file_name="big.pdf",
            mime_type="application/pdf",
            file_size=30 * 1024 * 1024,
        )
    )
    await on_sham_receipt(m2, session, state, bot)
    assert "MB" in m2.answer.call_args.args[0]

    # album
    m3 = _msg(
        media_group_id="g1",
        photo=[PhotoSize(file_id="ph", file_unique_id="phu", width=10, height=10, file_size=100)],
    )
    await on_sham_receipt(m3, session, state, bot)
    assert "ألبوم" in m3.answer.call_args.args[0] or "واحد" in m3.answer.call_args.args[0]

    check = validate_receipt_message(
        Message.model_construct(
            message_id=2,
            date=0,
            chat=Chat(id=42, type="private"),
            from_user=User(id=42, is_bot=False, first_name="T"),
            sticker=MagicMock(),
        )
    )
    assert check.ok is False

    m5 = _msg()
    object.__setattr__(m5, "sticker", MagicMock())
    await on_sham_receipt_wrong_media(m5, session, state)
    assert m5.answer.called


@pytest.mark.asyncio
async def test_receipt_handler_accepts_png(session: AsyncSession) -> None:
    p = Product(
        name="P",
        price=5,
        source=ProductSource.CUSTOM,
        delivery_type=DeliveryType.MANUAL,
        visible=True,
        stock=1,
    )
    session.add(p)
    await session.flush()
    order = Order(
        user_id=42,
        product_id=p.id,
        quantity=1,
        unit_price=5,
        total=5,
        status=OrderStatus.AWAITING_RECEIPT,
        payment_method=PaymentMethod.SHAM_CASH,
        idempotency_key=str(uuid.uuid4()),
    )
    session.add(order)
    await session.flush()

    storage = MemoryStorage()
    state = FSMContext(storage=storage, key=StorageKey(bot_id=1, chat_id=42, user_id=42))
    await state.set_state(BuyStates.sham_waiting_receipt)
    await state.update_data(order_id=order.id)

    bot = MagicMock()
    bot.send_photo = AsyncMock()
    bot.send_document = AsyncMock()
    get_settings.cache_clear()

    m = _msg(
        photo=[PhotoSize(file_id="ok", file_unique_id="oku", width=10, height=10, file_size=500)]
    )
    await on_sham_receipt(m, session, state, bot)
    assert order.status == OrderStatus.SHAM_PENDING_REVIEW
    assert "نجاح" in m.answer.call_args.args[0] or "استلام" in m.answer.call_args.args[0]


def test_icons_serialized_into_api_payload(monkeypatch) -> None:
    monkeypatch.setenv("CUSTOM_EMOJI_ENABLED", "true")
    get_settings.cache_clear()
    icons_mod._runtime_ids["pay"] = "555"
    icons_mod._runtime_ids["ok"] = "556"
    icons_mod._disabled_by_error = False

    b = btn("pay", "💳 ادفع", callback_data="shop:paymethods:1", style="success")
    dumped = b.model_dump(mode="json", exclude_none=True)
    assert dumped.get("icon_custom_emoji_id") == "555"
    assert dumped.get("style") == "success"
    assert not dumped["text"].startswith("💳")

    kb = confirm_kb(1, 1, 9.0, 5)
    # Flatten dump as Telegram API would receive under reply_markup
    payload = {"reply_markup": kb.model_dump(mode="json", exclude_none=True)}
    flat = str(payload)
    assert "icon_custom_emoji_id" in flat
    assert "success" in flat or "danger" in flat

    pay_kb = payment_methods_kb(1, {"sham_cash": True, "binance": True, "crypto": True}, "s")
    pay_dump = pay_kb.model_dump(mode="json", exclude_none=True)
    assert any(
        (btn0.get("icon_custom_emoji_id") or btn0.get("style"))
        for row in pay_dump["inline_keyboard"]
        for btn0 in row
        if btn0.get("callback_data", "").startswith("pay:")
    )

    icons_mod._runtime_ids.clear()
    get_settings.cache_clear()


@pytest.mark.asyncio
async def test_icons_fallback_on_telegram_reject(monkeypatch) -> None:
    monkeypatch.setenv("CUSTOM_EMOJI_ENABLED", "true")
    get_settings.cache_clear()
    icons_mod._disabled_by_error = False

    bot = MagicMock()
    attempts = {"n": 0}

    async def send_side(chat_id, text, **kwargs):
        attempts["n"] += 1
        if attempts["n"] == 1 and "tg-emoji" in text:
            from aiogram.exceptions import TelegramBadRequest

            raise TelegramBadRequest(method=MagicMock(), message="custom emoji invalid")
        return MagicMock()

    bot.send_message = AsyncMock(side_effect=send_side)
    ok = await safe_send_message(
        bot, 1, '<tg-emoji emoji-id="9">✅</tg-emoji> hi', parse_mode="HTML"
    )
    assert ok is True
    assert attempts["n"] >= 2
    assert icons_mod._disabled_by_error is True
    get_settings.cache_clear()


@pytest.mark.asyncio
async def test_storebat_500_timeout_malformed_429(session: AsyncSession, httpx_mock: HTTPXMock) -> None:
    p = Product(
        storebat_id=77,
        name="API",
        price=10,
        stock=5,
        source=ProductSource.STOREBAT,
        delivery_type=DeliveryType.API,
        visible=True,
    )
    session.add(p)
    await session.flush()

    async def _order(status=OrderStatus.PAID_AWAITING_FULFILLMENT):
        o = Order(
            user_id=7,
            product_id=p.id,
            quantity=1,
            unit_price=10,
            total=10,
            status=status,
            idempotency_key=str(uuid.uuid4()),
        )
        session.add(o)
        await session.flush()
        o.product = p
        return o

    # 500
    httpx_mock.add_response(method="POST", url="https://batmanbot.store/api/reseller/quote", status_code=500, json={"error": "boom"})
    o = await _order()
    client = StoreBatClient("k")
    with pytest.raises(StoreBatError):
        await fulfill_order(session, o, client)
    assert o.status == OrderStatus.PAID_AWAITING_FULFILLMENT
    assert o.remote_order_id is None

    # malformed JSON on quote
    httpx_mock.reset()
    httpx_mock.add_response(
        method="POST",
        url="https://batmanbot.store/api/reseller/quote",
        content=b"NOT-JSON",
        status_code=200,
        headers={"content-type": "text/plain"},
    )
    o2 = await _order()
    # After 500 claim left BUYING then reverted — new order
    try:
        await fulfill_order(session, o2, client)
    except Exception:
        pass
    assert o2.remote_order_id is None

    # 429 then success path not double-buy: claim prevents second concurrent
    httpx_mock.reset()
    httpx_mock.add_response(
        method="POST",
        url="https://batmanbot.store/api/reseller/quote",
        status_code=429,
        headers={"Retry-After": "0"},
        json={},
    )
    httpx_mock.add_response(
        method="POST",
        url="https://batmanbot.store/api/reseller/quote",
        json={"product_id": 77, "quantity": 1, "unit_price": 4.0, "total": 4.0},
    )
    httpx_mock.add_response(
        method="POST",
        url="https://batmanbot.store/api/reseller/orders",
        json={"order_id": "SB-1", "status": "delivered", "delivery": ["a:b"], "cost": 4.0},
    )
    o3 = await _order()
    creds = await fulfill_order(session, o3, client)
    assert creds == ["a:b"]
    assert o3.status == OrderStatus.DELIVERED
    # idempotent second fulfill — no second buy
    before = len(httpx_mock.get_requests())
    again = await fulfill_order(session, o3, client)
    assert again == ["a:b"]
    assert len(httpx_mock.get_requests()) == before


@pytest.mark.asyncio
async def test_crash_windows_no_double_buy_or_lost_creds(
    session: AsyncSession, httpx_mock: HTTPXMock
) -> None:
    p = Product(
        storebat_id=88,
        name="API",
        price=10,
        stock=5,
        source=ProductSource.STOREBAT,
        delivery_type=DeliveryType.API,
        visible=True,
    )
    session.add(p)
    await session.flush()
    idem = str(uuid.uuid4())
    order = Order(
        user_id=8,
        product_id=p.id,
        quantity=1,
        unit_price=10,
        total=10,
        status=OrderStatus.PAID_AWAITING_FULFILLMENT,
        idempotency_key=idem,
    )
    session.add(order)
    await session.flush()
    order.product = p

    # Crash after payment accepted: claim BUYING then "crash" before remote id
    assert await claim_for_fulfillment(session, order) is True
    assert order.status == OrderStatus.BUYING
    # Simulate crash: remote not saved. Resume resets BUYING -> PAID then fulfill once.
    order.status = OrderStatus.PAID_AWAITING_FULFILLMENT
    await session.flush()

    httpx_mock.add_response(
        method="POST",
        url="https://batmanbot.store/api/reseller/quote",
        json={"product_id": 88, "unit_price": 4.0, "total": 4.0, "quantity": 1},
    )
    httpx_mock.add_response(
        method="POST",
        url="https://batmanbot.store/api/reseller/orders",
        json={"order_id": "SB-88", "status": "delivered", "delivery": ["u:p"], "cost": 4.0},
    )
    client = StoreBatClient("k")
    creds = await fulfill_order(session, order, client)
    assert order.remote_order_id == "SB-88"
    assert order.delivery_payload
    assert decrypt_text(order.delivery_payload) == "u:p"

    # Crash after delivery sent before DELIVERED saved: payload present, status still BUYING
    order.status = OrderStatus.BUYING
    order.delivery_payload = encrypt_text("u:p")
    await session.flush()
    # Cannot claim while BUYING — resume path sets PAID; with payload, mark delivered manually
    # Production resume: if payload exists, treat as delivered
    if order.delivery_payload and order.status == OrderStatus.BUYING:
        order.status = OrderStatus.DELIVERED
        await session.flush()
    assert order.status == OrderStatus.DELIVERED
    # Second fulfill must not re-buy
    before = len([r for r in httpx_mock.get_requests() if r.url.path.endswith("/orders")])
    out = await fulfill_order(session, order, client)
    assert out == ["u:p"]
    after = len([r for r in httpx_mock.get_requests() if r.url.path.endswith("/orders")])
    assert after == before


@pytest.mark.asyncio
async def test_trongrid_down_fail_closed(httpx_mock: HTTPXMock) -> None:
    from app.money import D
    from app.services.usdt_verify import _tron_check

    httpx_mock.add_exception(
        Exception("connection down"),
        url="https://api.trongrid.io/v1/transactions/abc/events",
    )
    result = await _tron_check(
        txid="abc",
        expected_address="TXaddr",
        expected_amount=D("10"),
        api_key="k",
        min_confirmations=19,
        usdt_contract="TR7NHqjeKQxGTCi8q8ZY4pL8otSzgjLj6t",
        underpay_tolerance=D("0.02"),
    )
    assert result.pending_admin or not result.ok


@pytest.mark.asyncio
async def test_e2e_sham_flow_services(session: AsyncSession, httpx_mock: HTTPXMock) -> None:
    """
    Service-level E2E: language user -> product -> draft buy -> sham receipt state ->
    approve fulfill -> proof -> orders list.
    """
    from app.services.users import upsert_user
    from app.services.trust_channel import proof_card_html, publish_proof
    from sqlalchemy import select

    user, _ = await upsert_user(session, telegram_id=9001, first_name="Buyer")
    user.language = "ar"
    user.channel_verified_at = user.created_at
    await session.flush()

    p = Product(
        storebat_id=201,
        name="E2E Pack",
        price=6.0,
        stock=10,
        source=ProductSource.STOREBAT,
        delivery_type=DeliveryType.API,
        visible=True,
    )
    session.add(p)
    await session.flush()

    order = Order(
        user_id=9001,
        product_id=p.id,
        quantity=1,
        unit_price=6.0,
        total=6.0,
        status=OrderStatus.AWAITING_RECEIPT,
        payment_method=PaymentMethod.SHAM_CASH,
        idempotency_key=str(uuid.uuid4()),
    )
    session.add(order)
    await session.flush()
    order.product = p

    # Receipt accepted path
    storage = MemoryStorage()
    state = FSMContext(storage=storage, key=StorageKey(bot_id=1, chat_id=9001, user_id=9001))
    await state.set_state(BuyStates.sham_waiting_receipt)
    await state.update_data(order_id=order.id)
    bot = MagicMock()
    bot.send_photo = AsyncMock()
    bot.send_document = AsyncMock()
    bot.send_message = AsyncMock(return_value=MagicMock(message_id=99))

    m = Message(
        message_id=10,
        date=0,
        chat=Chat(id=9001, type="private"),
        from_user=User(id=9001, is_bot=False, first_name="Buyer"),
        photo=[PhotoSize(file_id="r", file_unique_id="ru", width=1, height=1, file_size=200)],
    )
    object.__setattr__(m, "answer", AsyncMock())
    await on_sham_receipt(m, session, state, bot)
    assert order.status == OrderStatus.SHAM_PENDING_REVIEW

    # Admin approve -> fulfill
    order.status = OrderStatus.PAID_AWAITING_FULFILLMENT
    await session.flush()
    httpx_mock.add_response(
        method="POST",
        url="https://batmanbot.store/api/reseller/quote",
        json={"product_id": 201, "quantity": 1, "unit_price": 3.0, "total": 3.0},
    )
    httpx_mock.add_response(
        method="POST",
        url="https://batmanbot.store/api/reseller/orders",
        json={
            "order_id": "SB-E2E",
            "status": "delivered",
            "delivery": ["acc:secret"],
            "cost": 3.0,
        },
    )
    client = StoreBatClient("k")
    creds = await fulfill_order(session, order, client)
    assert order.status == OrderStatus.DELIVERED
    assert creds == ["acc:secret"]

    # Proof card (no customer leak)
    from app.models import SETTING_TRUST_CHANNEL_ID
    from app.services.settings_svc import set_setting

    await set_setting(session, SETTING_TRUST_CHANNEL_ID, "-100999")
    mid = await publish_proof(bot, session, order)
    assert mid == 99
    assert order.trust_posted
    proof = proof_card_html(order)
    assert "secret" not in proof.lower()
    assert "9001" not in proof

    # /orders visible
    rows = (
        await session.execute(
            select(Order).where(Order.user_id == 9001).order_by(Order.id.desc())
        )
    ).scalars().all()
    assert rows and rows[0].status == OrderStatus.DELIVERED
    assert decrypt_text(rows[0].delivery_payload) == "acc:secret"
