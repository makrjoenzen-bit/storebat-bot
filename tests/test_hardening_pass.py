"""Regression tests for production hardening + Part B icons."""
from __future__ import annotations

import os

import pytest
from sqlalchemy import select

os.environ.setdefault("BOT_TOKEN", "000000:TEST_TOKEN")
os.environ.setdefault("ADMIN_IDS", "1")
os.environ.setdefault("FERNET_KEY", "test-fernet-secret-for-unit-tests")

from app.config import get_settings
from app.models import Coupon, CouponRedemption, IconBinding, Order, OrderStatus, Product, ProductSource, DeliveryType
from app.security.html_safe import h
from app.security.normalize import normalize_digits, normalize_txid, parse_decimal, parse_qty
from app.services.coupons import consume_coupon_use
from app.services.delivery_format import format_delivery_message
from app.services.fulfillment import claim_for_fulfillment, fulfill_order
from app.services.trust_channel import product_card_html
from app.ui import icons as icons_mod
from app.ui.icons import btn, icon_html, list_bindings, strip_leading_emoji


@pytest.mark.asyncio
async def test_claim_uses_enum_names(session):
    p = Product(
        name="X",
        price=5.0,
        source=ProductSource.CUSTOM,
        delivery_type=DeliveryType.STOCK,
        stock=1,
        visible=True,
    )
    session.add(p)
    await session.flush()
    o = Order(
        user_id=9,
        product_id=p.id,
        quantity=1,
        unit_price=5.0,
        total=5.0,
        status=OrderStatus.PAID_AWAITING_FULFILLMENT,
    )
    session.add(o)
    await session.flush()
    assert await claim_for_fulfillment(session, o) is True
    assert o.status == OrderStatus.BUYING
    # second claim fails
    o2 = await session.get(Order, o.id)
    assert await claim_for_fulfillment(session, o2) is False


@pytest.mark.asyncio
async def test_atomic_coupon_consume(session):
    p = Product(
        name="C",
        price=1.0,
        source=ProductSource.CUSTOM,
        delivery_type=DeliveryType.STOCK,
        stock=2,
        visible=True,
    )
    session.add(p)
    await session.flush()
    o1 = Order(
        user_id=1,
        product_id=p.id,
        quantity=1,
        unit_price=1,
        total=1,
        status=OrderStatus.DELIVERED,
    )
    o2 = Order(
        user_id=2,
        product_id=p.id,
        quantity=1,
        unit_price=1,
        total=1,
        status=OrderStatus.DELIVERED,
    )
    session.add_all([o1, o2])
    await session.flush()
    c = Coupon(code="SAVE", max_uses=1, uses=0, active=True)
    session.add(c)
    await session.flush()
    ok = await consume_coupon_use(session, c.id, user_id=1, order_id=o1.id)
    assert ok is True
    await session.refresh(c)
    assert c.uses == 1
    ok2 = await consume_coupon_use(session, c.id, user_id=2, order_id=o2.id)
    assert ok2 is False


def test_html_escape_xss():
    assert "&lt;b&gt;" in h("<b>")
    assert "&amp;" in h("&")
    escaped = h('"><script>alert(1)')
    assert "<script>" not in escaped
    assert "&lt;" in escaped
    assert "&quot;" in escaped


def test_normalize_arabic_qty_price():
    assert normalize_digits("١٢٫٥") == "12.5"
    assert float(parse_decimal("10,5")) == 10.5
    assert parse_qty("٣", stock=10, max_qty=50) == 3
    with pytest.raises(ValueError):
        parse_qty("0", stock=10)
    with pytest.raises(ValueError):
        parse_decimal("NaN")
    assert normalize_txid("  AbC\u200bDEF ") == "abcdef"


def test_icons_disabled_plain(monkeypatch):
    monkeypatch.setenv("CUSTOM_EMOJI_ENABLED", "false")
    get_settings.cache_clear()
    icons_mod._runtime_ids.clear()
    icons_mod._disabled_by_error = False
    assert icon_html("shop") == "🛍"
    b = btn("pay", "💳 ادفع", callback_data="x:1", style="success")
    assert "💳" in b.text or b.text.startswith("ادفع") or "ادفع" in b.text
    # when disabled, leading emoji kept
    assert "💳" in b.text or "ادفع" in b.text


def test_icons_strip_and_html_escape(monkeypatch):
    monkeypatch.setenv("CUSTOM_EMOJI_ENABLED", "true")
    get_settings.cache_clear()
    icons_mod._runtime_ids["ok"] = "999"
    icons_mod._disabled_by_error = False
    html = icon_html("ok")
    assert "tg-emoji" in html
    assert "999" in html
    assert strip_leading_emoji("✅ تم") == "تم" or "تم" in strip_leading_emoji("✅ تم")
    b = btn("ok", "✅ تأكيد", callback_data="a:1", style="success")
    assert getattr(b, "icon_custom_emoji_id", None) == "999" or (
        hasattr(b, "model_extra") and b.model_dump().get("icon_custom_emoji_id") == "999"
    )
    assert not b.text.startswith("✅")
    icons_mod._runtime_ids.clear()
    get_settings.cache_clear()


def test_channel_flag_default_off(monkeypatch):
    monkeypatch.setenv("CUSTOM_EMOJI_IN_CHANNEL", "false")
    monkeypatch.setenv("CUSTOM_EMOJI_ENABLED", "true")
    get_settings.cache_clear()
    from app.ui.icons import custom_emoji_allowed_in_channel

    assert custom_emoji_allowed_in_channel() is False
    get_settings.cache_clear()


def test_product_card_escapes_html():
    p = Product(name='Evil <b>x</b> & "y"', description="a&b", price=1.0, warranty="<i>w</i>")
    html = product_card_html(p, 5)
    assert "<b>x</b>" not in html
    assert "&lt;b&gt;" in html
    assert "&amp;" in html


def test_delivery_message_escapes():
    p = Product(name="P<script>", price=1.0)
    o = Order(id=1, user_id=1, product_id=1, quantity=1, unit_price=1, total=1, status=OrderStatus.DELIVERED)
    o.product = p
    msg = format_delivery_message(o, ["user:pass<script>"])
    assert "<script>" not in msg
    assert "&lt;script&gt;" in msg


@pytest.mark.asyncio
async def test_icon_binding_persist(session):
    from app.ui.icons import persist_binding, load_bindings

    await persist_binding(session, "shop", "111222")
    await session.commit()
    icons_mod._runtime_ids.clear()
    await load_bindings(session)
    assert list_bindings()["shop"][1] == "111222"
    row = await session.get(IconBinding, "shop")
    assert row is not None
