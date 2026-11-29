from __future__ import annotations

import logging
from typing import Optional

from aiogram import Bot
from aiogram.types import InlineKeyboardButton, InlineKeyboardMarkup
from sqlalchemy.ext.asyncio import AsyncSession

from app.config import get_settings
from app.models import Order, PaymentMethod, Product
from app.models import SETTING_LANG
from app.services.crypto_box import decrypt_text
from app.security.html_safe import h
from app.services.masking import mask_ref
from app.services.pricing import money
from app.services.settings_svc import get_setting, resolve_trust_channel_id

logger = logging.getLogger(__name__)


_PAY_LABELS = {
    PaymentMethod.SHAM_CASH: "شام كاش",
    PaymentMethod.BINANCE: "Binance Pay",
    PaymentMethod.CRYPTO: "USDT",
    PaymentMethod.SUPPORT: "Support",
}


def restock_card_html(
    product: Product,
    *,
    added_qty: int,
    current_stock: int,
    lang: str = "en",
) -> str:
    header = "➕ <b>JUST RESTOCKED</b>" if lang != "ar" else "➕ <b>تم التزويد الآن</b>"
    bulk = ""
    tiers = product.__dict__.get("bulk_prices") or []
    if tiers:
        lines = [
            f"• {t.min_qty}+ → {money(t.unit_price)}"
            for t in sorted(tiers, key=lambda x: x.min_qty)
        ]
        bulk = "\n<b>Bulk pricing</b>\n" + "\n".join(lines)

    footer = (
        "Use /shop to see all products, or tap the button below to buy now!"
        if lang != "ar"
        else "استخدم /shop لعرض كل المنتجات، أو اضغط الزر أدناه للشراء الآن!"
    )
    return (
        f"{header}\n\n"
        f"🏷 <b>{product.name}</b>\n"
        f"➕ Added: <b>{added_qty}</b>\n"
        f"📦 Stock: <b>{current_stock}</b>\n"
        f"💰 Price: <b>{money(product.price)}</b>\n"
        f"🛡️ Warranty: <b>{product.warranty or '—'}</b>"
        f"{bulk}\n\n"
        f"{footer}"
    )


def sold_out_card_html(product: Product, lang: str = "ar") -> str:
    header = "🚫 <b>SOLD OUT</b>" if lang != "ar" else "🚫 <b>نفد المخزون</b>"
    return (
        f"{header}\n\n"
        f"🏷 <b>{product.name}</b>\n"
        f"💰 <s>{money(product.price)}</s>\n"
        f"❌ Sold out / نفد المخزون\n\n"
        f"اضغط 🔔 ليصلك تنبيه عند التوفر."
    )


def restock_keyboard(product: Product, bot_username: str) -> InlineKeyboardMarkup:
    url = f"https://t.me/{bot_username.lstrip('@')}?start=buy_{product.id}"
    return InlineKeyboardMarkup(
        inline_keyboard=[
            [
                InlineKeyboardButton(
                    text=f"🛒 Buy Now — {money(product.price)}",
                    url=url,
                )
            ]
        ]
    )


def sold_out_keyboard(product: Product, bot_username: str) -> InlineKeyboardMarkup:
    url = f"https://t.me/{bot_username.lstrip('@')}?start=notify_{product.id}"
    return InlineKeyboardMarkup(
        inline_keyboard=[
            [InlineKeyboardButton(text="🔔 أعلمني عند التوفر", url=url)]
        ]
    )


def mask_credentials(text: str) -> str:
    lines = [ln.strip() for ln in text.splitlines() if ln.strip()]
    masked: list[str] = []
    for line in lines:
        if ":" in line and "@" not in line.split(":", 1)[0]:
            left, right = line.split(":", 1)
            right = right.strip()
            if len(right) <= 4:
                masked.append(f"{left}: ****")
            else:
                masked.append(f"{left}: {right[:2]}****{right[-2:]}")
        elif len(line) <= 6:
            masked.append("****")
        else:
            masked.append(f"{line[:3]}****{line[-2:]}")
    return "\n".join(masked) if masked else "****"


def mask_username(username: str | None, user_id: int | None = None) -> str:
    if username:
        u = username.lstrip("@")
        if len(u) <= 2:
            return "@**"
        return f"@{u[0]}***{u[-1]}"
    if user_id is not None:
        s = str(user_id)
        return f"uid:{s[:2]}***{s[-2:]}" if len(s) > 4 else "uid:***"
    return "@***"


def payment_method_label(order: Order) -> str:
    if order.payment_method and order.payment_method in _PAY_LABELS:
        return _PAY_LABELS[order.payment_method]
    return "—"


def proof_card_html(order: Order, lang: str = "ar") -> str:
    """
    Trust Channel proof — NO customer name/username/ID, NO credentials,
    NO supplier_name, NO receipt images.
    """
    pay_label = payment_method_label(order)
    # Prefer txn number for Sham, else payment_ref, else order id
    raw_ref = order.receipt_txn_number or order.payment_ref or f"ORD{order.id}"
    amount = order.expected_pay_amount or order.total
    body = (
        f"طريقة الدفع: {pay_label}\n"
        f"المبلغ: {money(amount)}\n"
        f"مرجع الدفع: {mask_ref(raw_ref)}\n"
        f"مرجع الطلب: {mask_ref(str(order.id))}\n"
        f"المنتج: {h(order.product.name if order.product else 'Product')}\n"
        f"الكمية: {int(order.quantity)}\n"
        f"الإجمالي: {money(order.total)}"
    )
    return (
        f"✅ <b>تمت العملية بنجاح</b>\n\n"
        f"<blockquote>{body}</blockquote>"
    )


def proof_shop_keyboard(bot_username: str, product_id: int | None = None) -> InlineKeyboardMarkup:
    path = f"buy_{product_id}" if product_id else ""
    url = f"https://t.me/{bot_username.lstrip('@')}" + (f"?start={path}" if path else "")
    return InlineKeyboardMarkup(
        inline_keyboard=[
            [InlineKeyboardButton(text="🛒 تسوّق الآن", url=url)]
        ]
    )


async def publish_restock(
    bot: Bot,
    session: AsyncSession,
    product: Product,
    added_qty: int,
    current_stock: int,
) -> Optional[int]:
    channel_id = await resolve_trust_channel_id(session)
    if channel_id is None:
        return None
    lang = await get_setting(session, SETTING_LANG, get_settings().lang)
    username = get_settings().bot_username
    text = restock_card_html(
        product, added_qty=added_qty, current_stock=current_stock, lang=lang
    )
    kb = restock_keyboard(product, username)
    # Edit existing card if present
    if product.channel_message_id:
        try:
            await bot.edit_message_text(
                text,
                chat_id=channel_id,
                message_id=product.channel_message_id,
                reply_markup=kb,
                parse_mode="HTML",
                disable_web_page_preview=True,
            )
            product.channel_card_state = "available"
            await session.flush()
            return product.channel_message_id
        except Exception:
            pass
    msg = await bot.send_message(
        channel_id,
        text,
        reply_markup=kb,
        parse_mode="HTML",
        disable_web_page_preview=True,
    )
    product.channel_message_id = msg.message_id
    product.channel_card_state = "available"
    await session.flush()
    return msg.message_id


async def publish_sold_out(
    bot: Bot, session: AsyncSession, product: Product
) -> Optional[int]:
    channel_id = await resolve_trust_channel_id(session)
    if channel_id is None:
        return None
    lang = await get_setting(session, SETTING_LANG, get_settings().lang)
    username = get_settings().bot_username
    text = sold_out_card_html(product, lang=lang)
    kb = sold_out_keyboard(product, username)
    if product.channel_message_id:
        try:
            await bot.edit_message_text(
                text,
                chat_id=channel_id,
                message_id=product.channel_message_id,
                reply_markup=kb,
                parse_mode="HTML",
                disable_web_page_preview=True,
            )
            product.channel_card_state = "soldout"
            await session.flush()
            return product.channel_message_id
        except Exception:
            pass
    msg = await bot.send_message(
        channel_id, text, reply_markup=kb, parse_mode="HTML", disable_web_page_preview=True
    )
    product.channel_message_id = msg.message_id
    product.channel_card_state = "soldout"
    await session.flush()
    return msg.message_id


async def publish_proof(
    bot: Bot,
    session: AsyncSession,
    order: Order,
) -> Optional[int]:
    """Idempotent trust-channel proof post."""
    if order.trust_posted:
        return None
    channel_id = await resolve_trust_channel_id(session)
    if channel_id is None:
        return None
    cfg = get_settings()
    import asyncio

    from aiogram.exceptions import TelegramForbiddenError, TelegramRetryAfter

    text = proof_card_html(order, lang="ar")
    kb = proof_shop_keyboard(cfg.bot_username, order.product_id)
    msg = None
    for _ in range(3):
        try:
            msg = await bot.send_message(
                channel_id,
                text,
                reply_markup=kb,
                parse_mode="HTML",
                disable_web_page_preview=True,
            )
            break
        except TelegramRetryAfter as exc:
            await asyncio.sleep(float(exc.retry_after) + 0.5)
        except TelegramForbiddenError:
            return None
        except Exception:
            logger.exception("proof post failed")
            return None
    if msg is None:
        return None
    order.trust_posted = True
    await session.flush()
    return msg.message_id


async def maybe_auto_publish_proof(
    bot: Bot, session: AsyncSession, order: Order
) -> Optional[int]:
    cfg = get_settings()
    if not cfg.auto_post_proof:
        return None
    return await publish_proof(bot, session, order)


def product_card_html(product: Product, stock: int) -> str:
    from app.i18n import t

    if stock <= 0:
        stock_label = t("ar", "sold_out")
    elif stock < 999:
        stock_label = f"متوفر ({stock})"
    else:
        stock_label = "متوفر"
    desc = h(product.description or "—")
    return (
        f"🏷 <b>{h(product.name)}</b>\n"
        f"💰 السعر: <b>{money(product.price)}</b>\n"
        f"📦 المخزون: <b>{stock_label}</b>\n"
        f"🛡️ الضمان: <b>{h(product.warranty or '—')}</b>\n\n"
        f"📋 الوصف\n"
        f"<blockquote>{desc}</blockquote>"
    )


def confirm_purchase_html(product: Product, qty: int, unit: float, total: float) -> str:
    return (
        f"<b>تأكيد الشراء</b>\n\n"
        f"🏷 {h(product.name)}\n"
        f"💰 الوحدة: {money(unit)}\n"
        f"🔢 الكمية: <b>{int(qty)}</b>\n\n"
        f"<blockquote>💰 الإجمالي: {money(total)}</blockquote>"
    )


def payment_methods_html(total: float) -> str:
    return (
        "💰 <b>اختر طريقة الدفع</b>\n\n"
        f"<blockquote>🪙 المبلغ: {money(total)}</blockquote>"
    )


def proof_leak_scan(html: str, *, forbidden: list[str]) -> list[str]:
    """Return list of forbidden substrings found in proof HTML."""
    hits = []
    low = html.lower()
    for f in forbidden:
        if f and f.lower() in low:
            hits.append(f)
    return hits
