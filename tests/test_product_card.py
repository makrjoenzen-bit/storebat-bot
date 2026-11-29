from __future__ import annotations

import pytest
from aiogram.types import CopyTextButton, InlineKeyboardButton
from sqlalchemy.ext.asyncio import AsyncSession

from app.keyboards.shop import confirm_kb, product_card_kb, sham_cash_kb
from app.models import BulkPrice, Product, ProductSource, DeliveryType
from app.services.catalog import available_stock
from app.services.pricing import calculate_total, clamp_qty, money, unit_price_for_qty
from app.services.trust_channel import (
    confirm_purchase_html,
    product_card_html,
    restock_card_html,
    restock_keyboard,
)


@pytest.mark.asyncio
async def test_product_card_html_and_deep_link(session: AsyncSession) -> None:
    product = Product(
        name="ChatGPT Plus",
        price=4.5,
        warranty="7 days",
        description="Official account with warranty",
        stock=12,
        source=ProductSource.CUSTOM,
        delivery_type=DeliveryType.STOCK,
        visible=True,
    )
    session.add(product)
    await session.flush()

    html = product_card_html(product, stock=12)
    assert "ChatGPT Plus" in html
    assert "$4.50" in html
    assert "12" in html
    assert "<blockquote>Official account with warranty</blockquote>" in html

    kb = product_card_kb(product.id, product.price, stock=12)
    assert "🛒" in kb.inline_keyboard[0][0].text
    assert "$4.50" in kb.inline_keyboard[0][0].text
    assert "Buy on the website" not in str(kb.model_dump())

    restock = restock_card_html(product, added_qty=5, current_stock=12, lang="en")
    assert "JUST RESTOCKED" in restock
    rkb = restock_keyboard(product, "TestStoreBot")
    url = rkb.inline_keyboard[0][0].url
    assert url == f"https://t.me/TestStoreBot?start=buy_{product.id}"


@pytest.mark.asyncio
async def test_quantity_stepper_math(session: AsyncSession) -> None:
    product = Product(
        name="Bulk VPN",
        price=10.0,
        stock=5,
        source=ProductSource.CUSTOM,
        delivery_type=DeliveryType.MANUAL,
        visible=True,
    )
    session.add(product)
    await session.flush()
    session.add_all(
        [
            BulkPrice(product_id=product.id, min_qty=3, unit_price=9.0),
            BulkPrice(product_id=product.id, min_qty=5, unit_price=8.0),
        ]
    )
    await session.flush()
    await session.refresh(product, attribute_names=["bulk_prices"])

    assert clamp_qty(1, 5) == 1
    assert clamp_qty(0, 5) == 1
    assert clamp_qty(9, 5) == 5
    assert clamp_qty(3, 5) == 3

    assert unit_price_for_qty(product, 1) == 10.0
    assert unit_price_for_qty(product, 3) == 9.0
    assert unit_price_for_qty(product, 5) == 8.0

    breakdown = calculate_total(product, 3)
    assert breakdown.unit_price == 9.0
    assert breakdown.total == 27.0

    confirm = confirm_purchase_html(product, 3, 9.0, 27.0)
    assert "$27.00" in confirm
    assert "blockquote" in confirm

    kb = confirm_kb(order_id=1, qty=2, total=18.0, stock=5)
    texts = [btn.text for row in kb.inline_keyboard for btn in row]
    assert "➖" in texts
    assert "2" in texts
    assert "➕" in texts
    assert any("Pay" in t or "ادفع" in t or "💳" in t for t in texts)

    # at max stock, no plus
    kb_max = confirm_kb(order_id=1, qty=5, total=40.0, stock=5)
    texts_max = [btn.text for row in kb_max.inline_keyboard for btn in row]
    assert "➕" not in texts_max
    assert "➖" in texts_max

    stock = await available_stock(product)
    assert stock == 5


def test_copy_text_button_for_sham() -> None:
    kb = sham_cash_kb(order_id=7, account="0999123456")
    btn = kb.inline_keyboard[0][0]
    assert isinstance(btn, InlineKeyboardButton)
    assert isinstance(btn.copy_text, CopyTextButton)
    assert btn.copy_text.text == "0999123456"
    assert "نسخ" in btn.text
    assert money(12.5) == "$12.50"
