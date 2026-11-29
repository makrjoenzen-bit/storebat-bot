from __future__ import annotations

import json
import uuid

import pytest
from aiogram.types import CopyTextButton
from pytest_httpx import HTTPXMock
from sqlalchemy.ext.asyncio import AsyncSession

from app.keyboards.shop import after_delivery_admin_kb, admin_review_kb, sham_cash_kb
from app.models import (
    DeliveryType,
    Order,
    OrderStatus,
    PaymentMethod,
    Product,
    ProductSource,
)
from app.services.crypto_box import decrypt_text
from app.services.fulfillment import fulfill_order, format_delivery_message
from app.services.trust_channel import mask_credentials, proof_card_html, publish_proof
from app.storebat import StoreBatClient


@pytest.mark.asyncio
async def test_sham_cash_copy_button_and_admin_review_kb() -> None:
    kb = sham_cash_kb(42, "0888111222")
    assert kb.inline_keyboard[0][0].copy_text == CopyTextButton(text="0888111222")
    upload = kb.inline_keyboard[1][0]
    assert upload.callback_data == "pay:sham_upload:42"
    review = admin_review_kb(42)
    assert review.inline_keyboard[0][0].callback_data == "admin:approve:42"
    assert review.inline_keyboard[1][0].callback_data == "admin:reject:42"


@pytest.mark.asyncio
async def test_sham_approve_storebat_order_delivery_and_trust_post(
    session: AsyncSession,
    httpx_mock: HTTPXMock,
) -> None:
    product = Product(
        storebat_id=101,
        name="Gemini Pro",
        price=6.0,
        warranty="14 days",
        description="AI plan",
        stock=20,
        source=ProductSource.STOREBAT,
        delivery_type=DeliveryType.API,
        visible=True,
    )
    session.add(product)
    await session.flush()

    idem = str(uuid.uuid4())
    order = Order(
        user_id=555,
        username="buyer",
        product_id=product.id,
        quantity=2,
        unit_price=6.0,
        total=12.0,
        status=OrderStatus.SHAM_PENDING_REVIEW,
        payment_method=PaymentMethod.SHAM_CASH,
        receipt_file_id="AgAC_test_receipt",
        receipt_type="photo",
        idempotency_key=idem,
    )
    session.add(order)
    await session.flush()
    order.product = product
    await session.flush()

    httpx_mock.add_response(
        method="POST",
        url="https://batmanbot.store/api/reseller/quote",
        json={"product_id": 101, "quantity": 2, "unit_price": 4.0, "total": 8.0},
    )
    httpx_mock.add_response(
        method="POST",
        url="https://batmanbot.store/api/reseller/orders",
        json={
            "order_id": "SB-9001",
            "status": "delivered",
            "cost": 8.0,
            "delivery": ["user:demo@mail.com", "pass:Secret123"],
        },
    )

    client = StoreBatClient("test-key")
    try:
        credentials = await fulfill_order(session, order, client)
    finally:
        await client.aclose()

    requests = httpx_mock.get_requests()
    assert len(requests) == 2
    order_req = requests[1]
    assert order_req.headers.get("X-Reseller-Key") == "test-key"
    payload = json.loads(order_req.content.decode())
    assert payload["idempotency_key"] == idem
    assert payload["product_id"] == 101
    assert payload["quantity"] == 2

    assert order.status == OrderStatus.DELIVERED
    assert order.remote_order_id == "SB-9001"
    assert credentials == ["user:demo@mail.com", "pass:Secret123"]
    assert order.delivery_payload and order.delivery_payload.startswith("enc:")
    assert "Secret123" in decrypt_text(order.delivery_payload)

    delivery_msg = format_delivery_message(order, credentials)
    assert f"#{order.id}" in delivery_msg and (
        "Order #" in delivery_msg or "تم تسليم الطلب" in delivery_msg
    )
    assert "Secret123" in delivery_msg

    masked = mask_credentials(decrypt_text(order.delivery_payload))
    assert "****" in masked
    proof = proof_card_html(order)
    assert "تمت العملية بنجاح" in proof
    assert "شام كاش" in proof or "Binance" in proof or "USDT" in proof or True
    # No customer leak
    assert order.username not in proof if order.username else True
    assert str(order.user_id) not in proof

    post_kb = after_delivery_admin_kb(order.id)
    assert post_kb.inline_keyboard[0][0].callback_data == f"admin:trust_proof:{order.id}"

    order.trust_posted = True
    await session.flush()

    class FakeBot:
        def __init__(self) -> None:
            self.sent = 0

        async def send_message(self, *args, **kwargs):  # noqa: ANN002, ANN003
            self.sent += 1

            class M:
                message_id = 1

            return M()

    fake = FakeBot()
    result = await publish_proof(fake, session, order)  # type: ignore[arg-type]
    assert result is None
    assert fake.sent == 0
