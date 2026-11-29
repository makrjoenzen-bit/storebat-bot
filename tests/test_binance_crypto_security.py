from __future__ import annotations

import logging

import pytest

from app.handlers.payment import (
    paste_ref_admin_review_html,
    resolve_paste_ref_verification,
)
from app.keyboards.shop import admin_review_kb
from app.models import (
    DeliveryType,
    Order,
    OrderStatus,
    PaymentMethod,
    Product,
    ProductSource,
)
from app.storebat import StoreBatError, normalize_product, parse_order, parse_quote


@pytest.mark.asyncio
async def test_no_api_key_never_auto_verifies_binance_or_crypto() -> None:
    assert (
        await resolve_paste_ref_verification(
            state_name="BuyStates:binance_waiting_ref",
            payment_ref="BN-123",
            amount=12.0,
            binance_api_key="",
        )
        is False
    )
    assert (
        await resolve_paste_ref_verification(
            state_name="BuyStates:crypto_waiting_ref",
            payment_ref="0xdeadbeef",
            amount=12.0,
            binance_api_key="   ",
            usdt_api_key="",
        )
        is False
    )


@pytest.mark.asyncio
async def test_api_key_present_but_verify_fails_routes_to_admin() -> None:
    # _try_binance_verify currently fail-closes even with a key.
    assert (
        await resolve_paste_ref_verification(
            state_name="BuyStates:binance_waiting_ref",
            payment_ref="BN-999",
            amount=5.0,
            expected_pay_id="pay",
            binance_api_key="live-key",
            binance_api_secret="",  # secret missing => fail closed
        )
        is False
    )
    # Crypto without USDT API key fail-closes to admin.
    assert (
        await resolve_paste_ref_verification(
            state_name="BuyStates:crypto_waiting_ref",
            payment_ref="a" * 64,
            amount=5.0,
            expected_address="TXaddr",
            usdt_api_key="",
        )
        is False
    )


def test_paste_ref_admin_review_matches_sham_approve_reject_buttons() -> None:
    product = Product(
        id=1,
        name="Test Product",
        price=9.0,
        source=ProductSource.CUSTOM,
        delivery_type=DeliveryType.STOCK,
    )
    order = Order(
        id=77,
        user_id=555,
        username="buyer",
        product_id=1,
        quantity=2,
        unit_price=9.0,
        total=18.0,
        status=OrderStatus.AWAITING_PAYMENT,
        payment_method=PaymentMethod.BINANCE,
    )
    order.product = product

    html = paste_ref_admin_review_html(order, "ORDER-ID-123", "buyer")
    assert "Payment Review" in html
    assert "ORDER-ID-123" in html
    assert "Test Product" in html
    assert "#77" in html

    kb = admin_review_kb(77)
    assert kb.inline_keyboard[0][0].text == "✅ قبول وشراء فوري"
    assert kb.inline_keyboard[0][0].callback_data == "admin:approve:77"
    assert kb.inline_keyboard[1][0].text == "❌ رفض"
    assert kb.inline_keyboard[1][0].callback_data == "admin:reject:77"


def test_storebat_parse_error_logs_raw_json(caplog: pytest.LogCaptureFixture) -> None:
    weird = {"unexpected_shape": True, "delivery": 12345}
    with caplog.at_level(logging.ERROR, logger="app.storebat"):
        with pytest.raises(StoreBatError) as exc:
            parse_order(weird)
    assert exc.value.payload == weird
    assert any("raw JSON" in r.message for r in caplog.records)
    assert any("unexpected_shape" in r.message for r in caplog.records)

    with caplog.at_level(logging.ERROR, logger="app.storebat"):
        with pytest.raises(StoreBatError):
            normalize_product({"name": "no-id-field"})
    assert any("normalize_product" in r.message for r in caplog.records)

    with caplog.at_level(logging.ERROR, logger="app.storebat"):
        with pytest.raises(StoreBatError):
            parse_quote({"quote": ["not", "a", "dict"]}, product_id=1, quantity=1)
    assert any("quote" in r.message for r in caplog.records)
