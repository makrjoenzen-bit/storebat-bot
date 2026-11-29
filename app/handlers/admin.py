from __future__ import annotations

import logging

from aiogram import Bot, F, Router
from aiogram.filters import Command
from aiogram.fsm.context import FSMContext
from aiogram.types import CallbackQuery, Message
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.config import get_settings
from app.keyboards.admin import (
    admin_menu_kb,
    coupons_kb,
    delivery_type_kb,
    pending_orders_kb,
    product_admin_kb,
    products_list_kb,
    settings_kb,
    supplier_skip_kb,
)
from app.models import (
    SETTING_BINANCE_ENABLED,
    SETTING_BINANCE_PAY_ID,
    SETTING_CRYPTO_ENABLED,
    SETTING_LAST_STOREBAT_BALANCE_ERROR,
    SETTING_SHAM_ACCOUNT,
    SETTING_SHAM_ENABLED,
    SETTING_SHAM_QR_FILE_ID,
    SETTING_SUPPORT_ENABLED,
    SETTING_SUPPORT_USERNAME,
    SETTING_SYP_RATE,
    SETTING_TRUST_CHANNEL_ID,
    SETTING_USDT_ADDRESS,
    Coupon,
    DeliveryType,
    Order,
    OrderStatus,
    Product,
    ProductSource,
)
from app.services.catalog import (
    add_stock_lines,
    available_stock,
    get_product,
    sync_storebat_products,
)
from app.services.pricing import money
from app.services.settings_svc import (
    enabled_payment_methods,
    get_all_settings,
    get_setting,
    set_setting,
)
from app.services.trust_channel import publish_restock
from app.providers.storebat_provider import StoreBatProvider
from app.states import (
    AdminBan,
    AdminBroadcast,
    AdminCoupon,
    AdminCustomProduct,
    AdminEditProduct,
    AdminManualDelivery,
    AdminSearch,
    AdminSettings,
    AdminStock,
)
from app.storebat import StoreBatClient

logger = logging.getLogger(__name__)
router = Router(name="admin")


def _is_admin(user_id: int) -> bool:
    return get_settings().is_admin(user_id)


async def _guard(callback_or_message: CallbackQuery | Message) -> bool:
    uid = callback_or_message.from_user.id
    if not _is_admin(uid):
        if isinstance(callback_or_message, CallbackQuery):
            await callback_or_message.answer("Admins only", show_alert=True)
        else:
            await callback_or_message.answer("Admins only.")
        return False
    return True


@router.message(Command("admin"))
async def cmd_admin(message: Message) -> None:
    if not await _guard(message):
        return
    await message.answer("🛠 <b>Admin Panel</b>", reply_markup=admin_menu_kb(), parse_mode="HTML")


@router.callback_query(F.data == "admin:menu")
async def admin_menu(callback: CallbackQuery, state: FSMContext) -> None:
    if not await _guard(callback):
        return
    await state.clear()
    await callback.message.edit_text(
        "🛠 <b>Admin Panel</b>", reply_markup=admin_menu_kb(), parse_mode="HTML"
    )
    await callback.answer()


@router.callback_query(F.data == "admin:sync")
async def admin_sync(callback: CallbackQuery, session: AsyncSession, bot: Bot) -> None:
    if not await _guard(callback):
        return
    cfg = get_settings()
    if not cfg.storebat_api_key:
        await callback.answer("STOREBAT_API_KEY missing", show_alert=True)
        return
    await callback.answer("Syncing…")
    client = StoreBatClient(cfg.storebat_api_key, cfg.storebat_base_url)
    try:
        # Snapshot stocks before sync for 0->positive notify
        from app.models import Product as _P
        from sqlalchemy import select as _sel

        before = {
            r.id: r.stock
            for r in (
                await session.execute(_sel(_P).where(_P.source == ProductSource.STOREBAT))
            ).scalars().all()
        }
        created, updated = await sync_storebat_products(session, client)
        from app.services.notify_stock import notify_subscribers

        after_products = list(
            (
                await session.execute(_sel(_P).where(_P.source == ProductSource.STOREBAT))
            ).scalars().all()
        )
        for prod in after_products:
            prev = before.get(prod.id, 0)
            if prev <= 0 < (prod.stock or 0):
                result = await notify_subscribers(bot, session, prod)
                await callback.message.answer(
                    f"🔔 {prod.name}: أُرسل {result['sent']} تنبيه توفر"
                )
    except Exception as exc:
        logger.exception("sync failed")
        await callback.message.answer(f"❌ Sync failed: {exc}")
        return
    finally:
        await client.aclose()
    await callback.message.answer(
        f"✅ Sync done. Created: <b>{created}</b>, Updated: <b>{updated}</b>",
        parse_mode="HTML",
        reply_markup=admin_menu_kb(),
    )


@router.callback_query(F.data.startswith("admin:products:"))
async def admin_products(callback: CallbackQuery, session: AsyncSession) -> None:
    if not await _guard(callback):
        return
    source = callback.data.split(":")[-1]
    src = ProductSource.STOREBAT if source == "storebat" else ProductSource.CUSTOM
    result = await session.execute(
        select(Product).where(Product.source == src).order_by(Product.id.desc())
    )
    products = list(result.scalars().all())
    items = [(p.id, p.name, p.price) for p in products]
    title = "StoreBat" if src == ProductSource.STOREBAT else "Custom"
    await callback.message.edit_text(
        f"📦 <b>{title} products</b>",
        reply_markup=products_list_kb(items, source),
        parse_mode="HTML",
    )
    await callback.answer()


@router.callback_query(F.data.startswith("admin:product:"))
async def admin_product_detail(callback: CallbackQuery, session: AsyncSession) -> None:
    if not await _guard(callback):
        return
    pid = int(callback.data.split(":")[-1])
    product = await get_product(session, pid)
    if product is None:
        from app.ui.stale import answer_stale

        await answer_stale(callback)
        return
    stock = await available_stock(product)
    supplier_line = ""
    if product.supplier_name:
        supplier_line = f"🏪 Supplier: <code>{product.supplier_name}</code>\n"
    text = (
        f"🏷 <b>{product.name}</b>\n"
        f"💰 {money(product.price)}\n"
        f"📦 Stock: {stock}\n"
        f"🛡️ {product.warranty or '—'}\n"
        f"{supplier_line}"
        f"Source: {product.source.value} / {product.delivery_type.value}\n"
        f"Visible: {'yes' if product.visible else 'no'}\n\n"
        f"<blockquote>{product.description or '—'}</blockquote>"
    )
    await callback.message.edit_text(
        text,
        reply_markup=product_admin_kb(product.id, product.visible),
        parse_mode="HTML",
    )
    await callback.answer()


@router.callback_query(F.data.startswith("admin:toggle_vis:"))
async def admin_toggle_vis(callback: CallbackQuery, session: AsyncSession) -> None:
    if not await _guard(callback):
        return
    pid = int(callback.data.split(":")[-1])
    product = await session.get(Product, pid)
    if product is None:
        from app.ui.stale import answer_stale

        await answer_stale(callback)
        return
    product.visible = not product.visible
    await session.flush()
    await callback.answer("Updated")
    callback.data = f"admin:product:{pid}"
    await admin_product_detail(callback, session)


@router.callback_query(F.data.startswith("admin:edit_price:"))
async def admin_edit_price(callback: CallbackQuery, state: FSMContext) -> None:
    if not await _guard(callback):
        return
    pid = int(callback.data.split(":")[-1])
    await state.set_state(AdminEditProduct.price)
    await state.update_data(product_id=pid)
    await callback.message.answer("💰 Send new selling price (USD):")
    await callback.answer()


@router.callback_query(F.data.startswith("admin:edit_warranty:"))
async def admin_edit_warranty(callback: CallbackQuery, state: FSMContext) -> None:
    if not await _guard(callback):
        return
    pid = int(callback.data.split(":")[-1])
    await state.set_state(AdminEditProduct.warranty)
    await state.update_data(product_id=pid)
    await callback.message.answer("🛡️ Send new warranty text:")
    await callback.answer()


@router.callback_query(F.data.startswith("admin:edit_desc:"))
async def admin_edit_desc(callback: CallbackQuery, state: FSMContext) -> None:
    if not await _guard(callback):
        return
    pid = int(callback.data.split(":")[-1])
    await state.set_state(AdminEditProduct.description)
    await state.update_data(product_id=pid)
    await callback.message.answer("📋 Send new description:")
    await callback.answer()


@router.message(AdminEditProduct.price)
async def on_edit_price(message: Message, session: AsyncSession, state: FSMContext) -> None:
    if not await _guard(message):
        return
    data = await state.get_data()
    await state.clear()
    try:
        price = float((message.text or "").strip())
    except ValueError:
        await message.answer("Invalid number.")
        return
    product = await session.get(Product, int(data["product_id"]))
    if product:
        product.price = price
        await session.flush()
        await message.answer(f"✅ Price set to {money(price)}", reply_markup=admin_menu_kb())


@router.message(AdminEditProduct.warranty)
async def on_edit_warranty(message: Message, session: AsyncSession, state: FSMContext) -> None:
    if not await _guard(message):
        return
    data = await state.get_data()
    await state.clear()
    product = await session.get(Product, int(data["product_id"]))
    if product:
        product.warranty = (message.text or "").strip()
        await session.flush()
        await message.answer("✅ Warranty updated", reply_markup=admin_menu_kb())


@router.message(AdminEditProduct.description)
async def on_edit_desc(message: Message, session: AsyncSession, state: FSMContext) -> None:
    if not await _guard(message):
        return
    data = await state.get_data()
    await state.clear()
    product = await session.get(Product, int(data["product_id"]))
    if product:
        product.description = (message.text or "").strip()
        await session.flush()
        await message.answer("✅ Description updated", reply_markup=admin_menu_kb())


@router.callback_query(F.data.startswith("admin:publish_restock:"))
async def admin_publish_restock(
    callback: CallbackQuery, session: AsyncSession, bot: Bot
) -> None:
    if not await _guard(callback):
        return
    pid = int(callback.data.split(":")[-1])
    product = await get_product(session, pid)
    if product is None:
        from app.ui.stale import answer_stale

        await answer_stale(callback)
        return
    stock = await available_stock(product)
    msg_id = await publish_restock(bot, session, product, added_qty=stock, current_stock=stock)
    if msg_id is None:
        await callback.answer("Set Trust Channel ID first", show_alert=True)
        return
    await callback.answer("Published ✅")


@router.callback_query(F.data.startswith("admin:publish_soldout:"))
async def admin_publish_soldout(
    callback: CallbackQuery, session: AsyncSession, bot: Bot
) -> None:
    if not await _guard(callback):
        return
    from app.services.trust_channel import publish_sold_out

    pid = int(callback.data.split(":")[-1])
    product = await get_product(session, pid)
    if product is None:
        from app.ui.stale import answer_stale

        await answer_stale(callback)
        return
    msg_id = await publish_sold_out(bot, session, product)
    if msg_id is None:
        await callback.answer("Set Trust Channel ID first", show_alert=True)
        return
    await callback.answer("Sold-out card ✅")


@router.callback_query(F.data.startswith("admin:add_stock:"))
async def admin_add_stock(callback: CallbackQuery, state: FSMContext) -> None:
    if not await _guard(callback):
        return
    pid = int(callback.data.split(":")[-1])
    await state.set_state(AdminStock.waiting_lines)
    await state.update_data(product_id=pid)
    await callback.message.answer(
        "📥 Send stock lines (one credential per line). You can paste multiple lines."
    )
    await callback.answer()


@router.message(AdminStock.waiting_lines)
async def on_stock_lines(
    message: Message, session: AsyncSession, state: FSMContext, bot: Bot
) -> None:
    if not await _guard(message):
        return
    data = await state.get_data()
    await state.clear()
    pid = int(data["product_id"])
    lines = (message.text or "").splitlines()
    product = await get_product(session, pid)
    prev_stock = await available_stock(product) if product else 0
    added = await add_stock_lines(session, pid, lines)
    product = await get_product(session, pid)
    stock = await available_stock(product) if product else 0
    await message.answer(
        f"✅ Added {added} lines. Stock now: {stock}",
        reply_markup=admin_menu_kb(),
    )
    if product and added and prev_stock <= 0 < stock:
        from app.services.notify_stock import notify_subscribers

        result = await notify_subscribers(bot, session, product)
        await message.answer(
            f"🔔 تنبيهات التوفر: أُرسل {result['sent']} · تخطّي {result['skipped']} · فشل {result['failed']}"
        )
        from app.services.trust_channel import publish_restock

        await publish_restock(bot, session, product, added_qty=added, current_stock=stock)
    elif product and added:
        from aiogram.types import InlineKeyboardButton, InlineKeyboardMarkup

        kb = InlineKeyboardMarkup(
            inline_keyboard=[
                [
                    InlineKeyboardButton(
                        text="📢 إعلان توفر",
                        callback_data=f"admin:publish_restock:{pid}",
                    )
                ]
            ]
        )
        await message.answer("Publish restock card?", reply_markup=kb)


# --- Custom product FSM ---


@router.callback_query(F.data == "admin:custom:new")
async def custom_new(callback: CallbackQuery, state: FSMContext) -> None:
    if not await _guard(callback):
        return
    await state.set_state(AdminCustomProduct.name)
    await callback.message.answer("➕ Product name:")
    await callback.answer()


@router.message(AdminCustomProduct.name)
async def custom_name(message: Message, state: FSMContext) -> None:
    if not await _guard(message):
        return
    await state.update_data(name=(message.text or "").strip())
    await state.set_state(AdminCustomProduct.price)
    await message.answer("💰 Price (USD):")


@router.message(AdminCustomProduct.price)
async def custom_price(message: Message, state: FSMContext) -> None:
    if not await _guard(message):
        return
    try:
        price = float((message.text or "").strip())
    except ValueError:
        await message.answer("Invalid price.")
        return
    await state.update_data(price=price)
    await state.set_state(AdminCustomProduct.warranty)
    await message.answer("🛡️ Warranty:")


@router.message(AdminCustomProduct.warranty)
async def custom_warranty(message: Message, state: FSMContext) -> None:
    if not await _guard(message):
        return
    await state.update_data(warranty=(message.text or "").strip())
    await state.set_state(AdminCustomProduct.supplier_name)
    await message.answer(
        "اسم التاجر الذي تشتري منه (يظهر لك فقط)",
        reply_markup=supplier_skip_kb(),
    )


@router.callback_query(F.data == "admin:supplier_skip")
async def custom_supplier_skip(callback: CallbackQuery, state: FSMContext) -> None:
    if not await _guard(callback):
        return
    await state.update_data(supplier_name="")
    await state.set_state(AdminCustomProduct.description)
    await callback.message.answer("📋 Description:")
    await callback.answer()


@router.message(AdminCustomProduct.supplier_name)
async def custom_supplier(message: Message, state: FSMContext) -> None:
    if not await _guard(message):
        return
    await state.update_data(supplier_name=(message.text or "").strip())
    await state.set_state(AdminCustomProduct.description)
    await message.answer("📋 Description:")


@router.message(AdminCustomProduct.description)
async def custom_description(message: Message, state: FSMContext) -> None:
    if not await _guard(message):
        return
    await state.update_data(description=(message.text or "").strip())
    await state.set_state(AdminCustomProduct.delivery_type)
    await message.answer("Delivery type:", reply_markup=delivery_type_kb())


@router.callback_query(F.data.startswith("admin:dtype:"))
async def custom_dtype(
    callback: CallbackQuery, session: AsyncSession, state: FSMContext
) -> None:
    if not await _guard(callback):
        return
    dtype = callback.data.split(":")[-1]
    data = await state.get_data()
    await state.clear()
    delivery = DeliveryType.STOCK if dtype == "stock" else DeliveryType.MANUAL
    product = Product(
        name=data["name"],
        price=float(data["price"]),
        warranty=data.get("warranty", ""),
        supplier_name=(data.get("supplier_name") or None) or None,
        description=data.get("description", ""),
        source=ProductSource.CUSTOM,
        delivery_type=delivery,
        stock=0,
        visible=True,
    )
    session.add(product)
    await session.flush()
    await callback.message.answer(
        f"✅ Custom product created: <b>{product.name}</b> (#{product.id})",
        parse_mode="HTML",
        reply_markup=product_admin_kb(product.id, True),
    )
    await callback.answer()


@router.callback_query(F.data == "admin:storebat_balance")
async def admin_storebat_balance(callback: CallbackQuery, session: AsyncSession) -> None:
    if not await _guard(callback):
        return
    cfg = get_settings()
    if not cfg.storebat_api_key:
        await callback.answer("STOREBAT_API_KEY missing", show_alert=True)
        return
    await callback.answer("Checking…")
    client = StoreBatClient(cfg.storebat_api_key, cfg.storebat_base_url)
    provider = StoreBatProvider(client)
    try:
        bal = await provider.balance()
    finally:
        await provider.aclose()
    if bal.available is not None:
        await set_setting(session, SETTING_LAST_STOREBAT_BALANCE_ERROR, "")
        await callback.message.answer(
            f"💰 <b>رصيد StoreBat</b>: <code>{bal.available}</code>",
            parse_mode="HTML",
            reply_markup=admin_menu_kb(),
        )
    else:
        reason = bal.unavailable_reason or "غير متاح عبر الـ API"
        await set_setting(session, SETTING_LAST_STOREBAT_BALANCE_ERROR, reason)
        await callback.message.answer(
            f"💰 رصيد StoreBat: <b>غير متاح عبر الـ API</b>\n"
            f"آخر سبب: <code>{reason}</code>",
            parse_mode="HTML",
            reply_markup=admin_menu_kb(),
        )


# --- Settings ---


@router.callback_query(F.data == "admin:settings")
async def admin_settings(callback: CallbackQuery, session: AsyncSession) -> None:
    if not await _guard(callback):
        return
    settings = await get_all_settings(session)
    enabled = await enabled_payment_methods(session)
    text = (
        "⚙️ <b>Payment & Channel Settings</b>\n\n"
        f"Sham: <code>{settings.get(SETTING_SHAM_ACCOUNT) or '—'}</code>\n"
        f"SYP rate: <code>{settings.get(SETTING_SYP_RATE) or '0'}</code>\n"
        f"Binance: <code>{settings.get(SETTING_BINANCE_PAY_ID) or '—'}</code>\n"
        f"USDT: <code>{settings.get(SETTING_USDT_ADDRESS) or '—'}</code>\n"
        f"Trust CH: <code>{settings.get(SETTING_TRUST_CHANNEL_ID) or '—'}</code>\n"
        f"Support: @{settings.get(SETTING_SUPPORT_USERNAME) or '—'}"
    )
    await callback.message.edit_text(
        text, reply_markup=settings_kb(enabled), parse_mode="HTML"
    )
    await callback.answer()


_SETTING_MAP = {
    "sham_account": (AdminSettings.sham_account, "Send Sham Cash account number:"),
    "sham_qr": (AdminSettings.sham_qr, "Send Sham Cash QR photo:"),
    "syp_rate": (AdminSettings.syp_rate, "Send SYP rate (e.g. 15000):"),
    "binance": (AdminSettings.binance_id, "Send Binance Pay ID:"),
    "usdt": (AdminSettings.usdt_address, "Send USDT address:"),
    "trust": (AdminSettings.trust_channel, "Send Trust Channel ID (e.g. -100…):"),
    "support": (AdminSettings.support_username, "Send support username (without @):"),
}


@router.callback_query(F.data.startswith("admin:set:"))
async def admin_set_start(callback: CallbackQuery, state: FSMContext) -> None:
    if not await _guard(callback):
        return
    key = callback.data.split(":")[-1]
    if key not in _SETTING_MAP:
        await callback.answer("Unknown", show_alert=True)
        return
    st, prompt = _SETTING_MAP[key]
    await state.set_state(st)
    await callback.message.answer(prompt)
    await callback.answer()


@router.message(AdminSettings.sham_account)
async def set_sham_account(message: Message, session: AsyncSession, state: FSMContext) -> None:
    if not await _guard(message):
        return
    await state.clear()
    await set_setting(session, SETTING_SHAM_ACCOUNT, (message.text or "").strip())
    await message.answer("✅ Saved", reply_markup=admin_menu_kb())


@router.message(AdminSettings.sham_qr, F.photo)
async def set_sham_qr(message: Message, session: AsyncSession, state: FSMContext) -> None:
    if not await _guard(message):
        return
    await state.clear()
    file_id = message.photo[-1].file_id
    await set_setting(session, SETTING_SHAM_QR_FILE_ID, file_id)
    await message.answer("✅ QR saved", reply_markup=admin_menu_kb())


@router.message(AdminSettings.syp_rate)
async def set_syp(message: Message, session: AsyncSession, state: FSMContext) -> None:
    if not await _guard(message):
        return
    await state.clear()
    await set_setting(session, SETTING_SYP_RATE, (message.text or "").strip())
    await message.answer("✅ Saved", reply_markup=admin_menu_kb())


@router.message(AdminSettings.binance_id)
async def set_binance(message: Message, session: AsyncSession, state: FSMContext) -> None:
    if not await _guard(message):
        return
    await state.clear()
    await set_setting(session, SETTING_BINANCE_PAY_ID, (message.text or "").strip())
    await message.answer("✅ Saved", reply_markup=admin_menu_kb())


@router.message(AdminSettings.usdt_address)
async def set_usdt(message: Message, session: AsyncSession, state: FSMContext) -> None:
    if not await _guard(message):
        return
    await state.clear()
    await set_setting(session, SETTING_USDT_ADDRESS, (message.text or "").strip())
    await message.answer("✅ Saved", reply_markup=admin_menu_kb())


@router.message(AdminSettings.trust_channel)
async def set_trust(message: Message, session: AsyncSession, state: FSMContext) -> None:
    if not await _guard(message):
        return
    await state.clear()
    await set_setting(session, SETTING_TRUST_CHANNEL_ID, (message.text or "").strip())
    await message.answer("✅ Saved", reply_markup=admin_menu_kb())


@router.message(AdminSettings.support_username)
async def set_support(message: Message, session: AsyncSession, state: FSMContext) -> None:
    if not await _guard(message):
        return
    await state.clear()
    await set_setting(
        session, SETTING_SUPPORT_USERNAME, (message.text or "").strip().lstrip("@")
    )
    await message.answer("✅ Saved", reply_markup=admin_menu_kb())


_PAY_TOGGLE = {
    "sham_cash": SETTING_SHAM_ENABLED,
    "binance": SETTING_BINANCE_ENABLED,
    "crypto": SETTING_CRYPTO_ENABLED,
    "support": SETTING_SUPPORT_ENABLED,
}


@router.callback_query(F.data.startswith("admin:toggle_pay:"))
async def toggle_pay(callback: CallbackQuery, session: AsyncSession) -> None:
    if not await _guard(callback):
        return
    key = callback.data.split(":")[-1]
    setting_key = _PAY_TOGGLE.get(key)
    if not setting_key:
        await callback.answer("Unknown")
        return
    current = await get_setting(session, setting_key, "1")
    new_val = "0" if current in {"1", "true", "yes"} else "1"
    await set_setting(session, setting_key, new_val)
    await callback.answer("Toggled")
    await admin_settings(callback, session)


# --- Coupons ---


@router.callback_query(F.data == "admin:coupons")
async def admin_coupons(callback: CallbackQuery, session: AsyncSession) -> None:
    if not await _guard(callback):
        return
    result = await session.execute(select(Coupon).order_by(Coupon.id.desc()))
    coupons = list(result.scalars().all())
    items = [(c.id, c.code, c.active) for c in coupons]
    await callback.message.edit_text(
        "🎟️ <b>Coupons</b>",
        reply_markup=coupons_kb(items),
        parse_mode="HTML",
    )
    await callback.answer()


@router.callback_query(F.data == "admin:coupon_new")
async def coupon_new(callback: CallbackQuery, state: FSMContext) -> None:
    if not await _guard(callback):
        return
    await state.set_state(AdminCoupon.code)
    await callback.message.answer("🎟️ Coupon code:")
    await callback.answer()


@router.message(AdminCoupon.code)
async def coupon_code(
    message: Message, session: AsyncSession, state: FSMContext
) -> None:
    if not await _guard(message):
        return
    data = await state.get_data()
    if data.get("ref_campaign"):
        await state.clear()
        raw = (message.text or "").strip()
        parts = [p.strip() for p in raw.split("|")]
        if len(parts) < 2:
            await message.answer("الصيغة: الاسم|العتبة|نص المكافأة")
            return
        from app.models import ReferralCampaign

        try:
            thr = int(parts[1])
        except ValueError:
            await message.answer("عتبة غير صالحة")
            return
        camp = ReferralCampaign(
            name=parts[0][:128],
            threshold=thr,
            reward_text=parts[2] if len(parts) > 2 else None,
            max_times_per_user=1,
            active=True,
        )
        session.add(camp)
        await session.flush()
        await message.answer(f"✅ حملة {camp.name} (≥{thr})", reply_markup=admin_menu_kb())
        return
    await state.update_data(code=(message.text or "").strip().upper())
    await state.set_state(AdminCoupon.percent)
    await message.answer("Percent discount (0 if none):")


@router.message(AdminCoupon.percent)
async def coupon_percent(message: Message, state: FSMContext) -> None:
    if not await _guard(message):
        return
    try:
        pct = float((message.text or "0").strip())
    except ValueError:
        await message.answer("Invalid")
        return
    await state.update_data(percent=pct)
    await state.set_state(AdminCoupon.fixed)
    await message.answer("Fixed USD discount (0 if none):")


@router.message(AdminCoupon.fixed)
async def coupon_fixed(message: Message, state: FSMContext) -> None:
    if not await _guard(message):
        return
    try:
        fixed = float((message.text or "0").strip())
    except ValueError:
        await message.answer("Invalid")
        return
    await state.update_data(fixed=fixed)
    await state.set_state(AdminCoupon.max_uses)
    await message.answer("Max uses (0 = unlimited):")


@router.message(AdminCoupon.max_uses)
async def coupon_max(
    message: Message, session: AsyncSession, state: FSMContext
) -> None:
    if not await _guard(message):
        return
    data = await state.get_data()
    await state.clear()
    try:
        max_uses = int((message.text or "0").strip())
    except ValueError:
        await message.answer("Invalid")
        return
    coupon = Coupon(
        code=data["code"],
        discount_percent=float(data.get("percent", 0)),
        discount_fixed=float(data.get("fixed", 0)),
        max_uses=max_uses,
        active=True,
    )
    session.add(coupon)
    await session.flush()
    await message.answer(f"✅ Coupon {coupon.code} created", reply_markup=admin_menu_kb())


@router.callback_query(F.data.startswith("admin:coupon_toggle:"))
async def coupon_toggle(callback: CallbackQuery, session: AsyncSession) -> None:
    if not await _guard(callback):
        return
    cid = int(callback.data.split(":")[-1])
    coupon = await session.get(Coupon, cid)
    if coupon:
        coupon.active = not coupon.active
        await session.flush()
    await admin_coupons(callback, session)


# --- Pending orders ---


@router.callback_query(F.data == "admin:pending")
async def admin_pending(callback: CallbackQuery, session: AsyncSession) -> None:
    if not await _guard(callback):
        return
    result = await session.execute(
        select(Order)
        .where(
            Order.status.in_(
                [
                    OrderStatus.SHAM_PENDING_REVIEW,
                    OrderStatus.PAID_AWAITING_FULFILLMENT,
                    OrderStatus.BUYING,
                    OrderStatus.POLLING,
                    OrderStatus.AWAITING_MANUAL_DELIVERY,
                    OrderStatus.AWAITING_PAYMENT,
                ]
            )
        )
        .order_by(Order.id.desc())
        .limit(30)
    )
    orders = list(result.scalars().all())
    items = []
    for o in orders:
        product = await session.get(Product, o.product_id)
        label = f"{product.name if product else '?'} [{o.status.value}]"
        items.append((o.id, label, o.total))
    await callback.message.edit_text(
        "📦 <b>Pending orders</b>",
        reply_markup=pending_orders_kb(items),
        parse_mode="HTML",
    )
    await callback.answer()


@router.callback_query(F.data.startswith("admin:order:"))
async def admin_order_detail(callback: CallbackQuery, session: AsyncSession) -> None:
    if not await _guard(callback):
        return
    oid = int(callback.data.split(":")[-1])
    order = await session.get(Order, oid)
    if order is None:
        from app.ui.stale import answer_stale

        await answer_stale(callback)
        return
    product = await session.get(Product, order.product_id)
    from app.keyboards.shop import admin_review_kb

    text = (
        f"🧾 Order <b>#{order.id}</b>\n"
        f"Status: {order.status.value}\n"
        f"User: @{order.username or '—'} (<code>{order.user_id}</code>)\n"
        f"Product: {product.name if product else '?'} × {order.quantity}\n"
        f"Total: {money(order.total)}\n"
        f"Pay: {order.payment_method.value if order.payment_method else '—'}\n"
        f"Ref: {order.payment_ref or '—'}"
    )
    await callback.message.edit_text(
        text, reply_markup=admin_review_kb(order.id), parse_mode="HTML"
    )
    await callback.answer()


# --- Stats / selfcheck / broadcast / search / ban ---


@router.callback_query(F.data == "admin:stats")
async def admin_stats(callback: CallbackQuery, session: AsyncSession) -> None:
    if not await _guard(callback):
        return
    from app.services.stats import build_stats

    text = await build_stats(session)
    await callback.message.edit_text(text, reply_markup=admin_menu_kb(), parse_mode="HTML")
    await callback.answer()


@router.callback_query(F.data == "admin:selfcheck")
@router.message(Command("selfcheck"))
async def admin_selfcheck(
    event: CallbackQuery | Message, session: AsyncSession, bot: Bot
) -> None:
    if not await _guard(event):
        return
    from app.services.selfcheck import format_selfcheck, run_selfcheck

    items = await run_selfcheck(session, bot=bot)
    text = format_selfcheck(items)
    if isinstance(event, CallbackQuery):
        await event.message.answer(text, parse_mode="HTML", reply_markup=admin_menu_kb())
        await event.answer()
    else:
        await event.answer(text, parse_mode="HTML", reply_markup=admin_menu_kb())


@router.callback_query(F.data == "admin:broadcast")
async def admin_broadcast_start(callback: CallbackQuery, state: FSMContext) -> None:
    if not await _guard(callback):
        return
    await state.set_state(AdminBroadcast.waiting_text)
    await callback.message.answer("📣 أرسل نص البث للزبائن:")
    await callback.answer()


@router.message(AdminBroadcast.waiting_text)
async def admin_broadcast_text(message: Message, state: FSMContext) -> None:
    if not await _guard(message):
        return
    text = (message.text or "").strip()
    if not text:
        await message.answer("نص فارغ.")
        return
    await state.update_data(broadcast_text=text)
    await state.set_state(AdminBroadcast.confirm)
    from aiogram.types import InlineKeyboardButton, InlineKeyboardMarkup

    kb = InlineKeyboardMarkup(
        inline_keyboard=[
            [
                InlineKeyboardButton(text="✅ تأكيد البث", callback_data="admin:broadcast_go"),
                InlineKeyboardButton(text="❌ إلغاء", callback_data="admin:menu"),
            ]
        ]
    )
    await message.answer(f"تأكيد البث؟\n\n<blockquote>{text}</blockquote>", reply_markup=kb, parse_mode="HTML")


@router.callback_query(F.data == "admin:broadcast_go")
async def admin_broadcast_go(
    callback: CallbackQuery, session: AsyncSession, state: FSMContext, bot: Bot
) -> None:
    if not await _guard(callback):
        return
    data = await state.get_data()
    await state.clear()
    text = data.get("broadcast_text") or ""
    from app.services.broadcast import list_broadcast_user_ids, run_broadcast

    user_ids = await list_broadcast_user_ids(session)
    await callback.message.answer(f"بدء البث لـ {len(user_ids)} مستخدم…")
    await callback.answer()

    from app.telegram_safe import safe_send_message

    async def send(uid: int) -> bool:
        return await safe_send_message(bot, uid, text, parse_mode="HTML")

    result = await run_broadcast(user_ids, send, throttle_s=0.05)
    await callback.message.answer(
        f"✅ البث اكتمل\nأرسل: {result.sent}\nمحظور/تخطّي: {result.skipped_blocked}\nفشل: {result.failed}",
        reply_markup=admin_menu_kb(),
    )


@router.callback_query(F.data == "admin:search")
async def admin_search_start(callback: CallbackQuery, state: FSMContext) -> None:
    if not await _guard(callback):
        return
    await state.set_state(AdminSearch.waiting_query)
    await callback.message.answer("🔎 أرسل رقم الطلب أو user id أو @username أو txid:")
    await callback.answer()


@router.message(AdminSearch.waiting_query)
async def admin_search_query(
    message: Message, session: AsyncSession, state: FSMContext
) -> None:
    if not await _guard(message):
        return
    data = await state.get_data()
    mode = data.get("search_mode")
    await state.clear()
    q = (message.text or "").strip()
    if mode == "customers":
        from aiogram.types import InlineKeyboardButton, InlineKeyboardMarkup

        from app.services.users import search_users

        users = await search_users(session, q)
        if not users:
            await message.answer("لا نتائج.", reply_markup=admin_menu_kb())
            return
        rows = [
            [
                InlineKeyboardButton(
                    text=f"{u.telegram_id} @{u.username or '—'} {u.first_name or ''}",
                    callback_data=f"admin:user:{u.telegram_id}",
                )
            ]
            for u in users[:15]
        ]
        rows.append([InlineKeyboardButton(text="↩️ رجوع", callback_data="admin:menu")])
        await message.answer(
            "👥 نتائج العملاء:",
            reply_markup=InlineKeyboardMarkup(inline_keyboard=rows),
        )
        return
    orders: list[Order] = []
    if q.isdigit():
        oid = int(q)
        o = await session.get(Order, oid)
        if o:
            orders.append(o)
        result = await session.execute(
            select(Order).where(Order.user_id == oid).order_by(Order.id.desc()).limit(20)
        )
        orders.extend(list(result.scalars().all()))
    else:
        uname = q.lstrip("@")
        result = await session.execute(
            select(Order)
            .where(
                (Order.username == uname)
                | (Order.payment_ref == q)
                | (Order.receipt_txn_number == q)
            )
            .order_by(Order.id.desc())
            .limit(20)
        )
        orders = list(result.scalars().all())
    seen: set[int] = set()
    uniq: list[Order] = []
    for o in orders:
        if o.id not in seen:
            seen.add(o.id)
            uniq.append(o)
    if not uniq:
        await message.answer("لا نتائج.", reply_markup=admin_menu_kb())
        return
    lines = ["🔎 نتائج البحث:"]
    for o in uniq[:15]:
        lines.append(
            f"#{o.id} uid={o.user_id} @{o.username or '—'} "
            f"{o.status.value} {money(o.total)} ref={o.payment_ref or '—'}"
        )
    await message.answer("\n".join(lines), reply_markup=admin_menu_kb())


@router.callback_query(F.data == "admin:ban")
async def admin_ban_start(callback: CallbackQuery, state: FSMContext) -> None:
    if not await _guard(callback):
        return
    await state.set_state(AdminBan.waiting_user)
    await callback.message.answer("🚫 أرسل user id للحظر:")
    await callback.answer()


@router.callback_query(F.data == "admin:unban")
async def admin_unban_start(callback: CallbackQuery, state: FSMContext) -> None:
    if not await _guard(callback):
        return
    await state.set_state(AdminBan.waiting_unban)
    await callback.message.answer("✅ أرسل user id لفك الحظر:")
    await callback.answer()


@router.message(AdminBan.waiting_user)
async def admin_ban_user(message: Message, session: AsyncSession, state: FSMContext) -> None:
    if not await _guard(message):
        return
    await state.clear()
    try:
        uid = int((message.text or "").strip())
    except ValueError:
        await message.answer("رقم غير صالح")
        return
    from app.models import User

    profile = await session.get(User, uid)
    if profile is None:
        profile = User(telegram_id=uid, is_banned=True)
        session.add(profile)
    else:
        profile.is_banned = True
    await session.flush()
    await message.answer(f"🚫 تم حظر {uid}", reply_markup=admin_menu_kb())


@router.message(AdminBan.waiting_unban)
async def admin_unban_user(
    message: Message, session: AsyncSession, state: FSMContext
) -> None:
    if not await _guard(message):
        return
    await state.clear()
    try:
        uid = int((message.text or "").strip())
    except ValueError:
        await message.answer("رقم غير صالح")
        return
    from app.models import User

    profile = await session.get(User, uid)
    if profile:
        profile.is_banned = False
        await session.flush()
    await message.answer(f"✅ تم فك حظر {uid}", reply_markup=admin_menu_kb())


@router.callback_query(F.data.startswith("admin:edit_category:"))
async def admin_edit_category(callback: CallbackQuery, state: FSMContext) -> None:
    if not await _guard(callback):
        return
    pid = int(callback.data.split(":")[-1])
    await state.set_state(AdminEditProduct.category)
    await state.update_data(product_id=pid)
    await callback.message.answer("🗂 أرسل اسم التصنيف (أو - للمسح):")
    await callback.answer()


@router.message(AdminEditProduct.category)
async def on_edit_category(
    message: Message, session: AsyncSession, state: FSMContext
) -> None:
    if not await _guard(message):
        return
    data = await state.get_data()
    await state.clear()
    product = await session.get(Product, int(data["product_id"]))
    if product:
        raw = (message.text or "").strip()
        product.category = None if raw in {"-", ""} else raw[:128]
        await session.flush()
        await message.answer("✅ تم تحديث التصنيف", reply_markup=admin_menu_kb())


@router.callback_query(F.data.startswith("admin:edit_lowstock:"))
async def admin_edit_lowstock(callback: CallbackQuery, state: FSMContext) -> None:
    if not await _guard(callback):
        return
    pid = int(callback.data.split(":")[-1])
    await state.set_state(AdminEditProduct.low_stock)
    await state.update_data(product_id=pid)
    await callback.message.answer("📉 أرسل حد التنبيه (رقم):")
    await callback.answer()


@router.message(AdminEditProduct.low_stock)
async def on_edit_lowstock(
    message: Message, session: AsyncSession, state: FSMContext
) -> None:
    if not await _guard(message):
        return
    data = await state.get_data()
    await state.clear()
    try:
        thr = int((message.text or "").strip())
    except ValueError:
        await message.answer("رقم غير صالح")
        return
    product = await session.get(Product, int(data["product_id"]))
    if product:
        product.low_stock_threshold = max(0, thr)
        product.low_stock_alerted = False
        await session.flush()
        await message.answer("✅ تم تحديث حد المخزون", reply_markup=admin_menu_kb())


# --- Customers / referrals / bulk retry ---


@router.callback_query(F.data == "admin:customers")
async def admin_customers(callback: CallbackQuery, state: FSMContext) -> None:
    if not await _guard(callback):
        return
    await state.set_state(AdminSearch.waiting_query)
    await state.update_data(search_mode="customers")
    await callback.message.answer("👥 أرسل ID أو @username أو الاسم للبحث عن زبون:")
    await callback.answer()


@router.callback_query(F.data.startswith("admin:user:"))
async def admin_user_profile(callback: CallbackQuery, session: AsyncSession) -> None:
    if not await _guard(callback):
        return
    from aiogram.types import InlineKeyboardButton, InlineKeyboardMarkup
    from sqlalchemy import func, select

    from app.models import Order, OrderStatus, User
    from app.services.referrals import count_invites
    from app.services.users import customer_block_html, display_name

    uid = int(callback.data.split(":")[-1])
    user = await session.get(User, uid)
    if user is None:
        from app.ui.stale import answer_stale

        await answer_stale(callback)
        return
    orders_count = (
        await session.execute(
            select(func.count()).select_from(Order).where(Order.user_id == uid)
        )
    ).scalar_one()
    spent = (
        await session.execute(
            select(func.coalesce(func.sum(Order.total), 0)).where(
                Order.user_id == uid, Order.status == OrderStatus.DELIVERED
            )
        )
    ).scalar_one()
    recent = list(
        (
            await session.execute(
                select(Order).where(Order.user_id == uid).order_by(Order.id.desc()).limit(5)
            )
        ).scalars().all()
    )
    refs = await count_invites(session, uid)
    lines = [
        customer_block_html(user),
        f"تاريخ الانضمام: {user.created_at}",
        f"اللغة: {user.language or '—'}",
        f"الطلبات: {orders_count} · المنفق: {money(float(spent))}",
        f"الدعوات: {refs}",
        "آخر الطلبات:",
    ]
    for o in recent:
        lines.append(f"• #{o.id} {o.status.value} {money(o.total)}")
    ban_label = "✅ فك حظر" if user.is_banned else "🚫 حظر"
    kb = InlineKeyboardMarkup(
        inline_keyboard=[
            [
                InlineKeyboardButton(
                    text=ban_label,
                    callback_data=f"admin:{'unban_uid' if user.is_banned else 'ban_uid'}:{uid}",
                )
            ],
            [
                InlineKeyboardButton(
                    text="📄 تصدير CSV",
                    callback_data=f"admin:export_user:{uid}",
                )
            ],
            [InlineKeyboardButton(text="↩️ رجوع", callback_data="admin:menu")],
        ]
    )
    await callback.message.answer("\n".join(lines), reply_markup=kb, parse_mode="HTML")
    await callback.answer()


@router.callback_query(F.data.startswith("admin:export_user:"))
async def admin_export_user(
    callback: CallbackQuery, session: AsyncSession, bot: Bot
) -> None:
    if not await _guard(callback):
        return
    import csv
    import io

    from aiogram.types import BufferedInputFile
    from sqlalchemy import select

    from app.models import Order, User

    uid = int(callback.data.split(":")[-1])
    user = await session.get(User, uid)
    orders = list(
        (
            await session.execute(
                select(Order).where(Order.user_id == uid).order_by(Order.id)
            )
        ).scalars().all()
    )
    def _csv_cell(value: object) -> str:
        s = "" if value is None else str(value)
        if s and s[0] in {"=", "+", "-", "@"}:
            return "'" + s
        return s

    buf = io.StringIO()
    w = csv.writer(buf)
    w.writerow(["order_id", "status", "total", "created_at", "payment_method"])
    for o in orders:
        w.writerow(
            [
                o.id,
                _csv_cell(o.status.value),
                o.total,
                o.created_at,
                _csv_cell(o.payment_method.value if o.payment_method else ""),
            ]
        )
    data = buf.getvalue().encode("utf-8-sig")
    await bot.send_document(
        callback.from_user.id,
        BufferedInputFile(data, filename=f"user_{uid}_orders.csv"),
        caption=f"CSV للزبون {uid}",
    )
    await callback.answer("تم التصدير")


@router.callback_query(F.data.startswith("admin:ban_uid:"))
async def admin_ban_uid(callback: CallbackQuery, session: AsyncSession) -> None:
    if not await _guard(callback):
        return
    from app.models import User

    uid = int(callback.data.split(":")[-1])
    user = await session.get(User, uid)
    if user:
        user.is_banned = True
        await session.flush()
    await callback.answer("محظور")


@router.callback_query(F.data.startswith("admin:unban_uid:"))
async def admin_unban_uid(callback: CallbackQuery, session: AsyncSession) -> None:
    if not await _guard(callback):
        return
    from app.models import User

    uid = int(callback.data.split(":")[-1])
    user = await session.get(User, uid)
    if user:
        user.is_banned = False
        await session.flush()
    await callback.answer("تم فك الحظر")


@router.callback_query(F.data == "admin:ref_campaigns")
async def admin_ref_campaigns(callback: CallbackQuery, session: AsyncSession) -> None:
    if not await _guard(callback):
        return
    from aiogram.types import InlineKeyboardButton, InlineKeyboardMarkup

    from app.services.referrals import active_campaigns
    from app.models import ReferralCampaign
    from sqlalchemy import select

    result = await session.execute(select(ReferralCampaign).order_by(ReferralCampaign.id.desc()))
    camps = list(result.scalars().all())
    rows = [
        [
            InlineKeyboardButton(
                text=f"{'✅' if c.active else '❌'} {c.name} (≥{c.threshold})",
                callback_data=f"admin:ref_toggle:{c.id}",
            )
        ]
        for c in camps
    ]
    rows.insert(
        0, [InlineKeyboardButton(text="➕ حملة جديدة", callback_data="admin:ref_new")]
    )
    rows.append([InlineKeyboardButton(text="↩️ رجوع", callback_data="admin:menu")])
    await callback.message.edit_text(
        "🎁 <b>حملات الدعوات</b>",
        reply_markup=InlineKeyboardMarkup(inline_keyboard=rows),
        parse_mode="HTML",
    )
    await callback.answer()


@router.callback_query(F.data == "admin:ref_new")
async def admin_ref_new(callback: CallbackQuery, state: FSMContext) -> None:
    if not await _guard(callback):
        return
    await state.set_state(AdminCoupon.code)  # reuse briefly — store as ref campaign
    await state.update_data(ref_campaign=True)
    await callback.message.answer(
        "🎁 أرسل: الاسم|العتبة|نص المكافأة (مثال: عرض10|10|حساب مجاني)"
    )
    await callback.answer()


@router.callback_query(F.data.startswith("admin:ref_toggle:"))
async def admin_ref_toggle(callback: CallbackQuery, session: AsyncSession) -> None:
    if not await _guard(callback):
        return
    from app.models import ReferralCampaign

    cid = int(callback.data.split(":")[-1])
    camp = await session.get(ReferralCampaign, cid)
    if camp:
        camp.active = not camp.active
        await session.flush()
    await admin_ref_campaigns(callback, session)


@router.callback_query(F.data.startswith("admin:ref_grant:"))
async def admin_ref_grant(
    callback: CallbackQuery, session: AsyncSession, bot: Bot, state: FSMContext
) -> None:
    if not await _guard(callback):
        return
    from app.models import ReferralCampaign, ReferralReward
    from app.services.catalog import add_stock_lines, get_product, available_stock
    from app.services.fulfillment import pop_local_stock
    from app.services.referrals import grant_reward

    rid = int(callback.data.split(":")[-1])
    reward = await session.get(ReferralReward, rid)
    if reward is None:
        from app.ui.stale import answer_stale

        await answer_stale(callback)
        return
    if reward.status == "granted":
        await callback.answer("تم المنح مسبقاً", show_alert=True)
        return
    camp = await session.get(ReferralCampaign, reward.campaign_id)
    creds: list[str] = []
    if camp and camp.reward_product_id:
        product = await get_product(session, camp.reward_product_id)
        if product is None:
            await callback.answer("منتج المكافأة مفقود", show_alert=True)
            return
        # Create a temporary order-like claim via stock pop using reward id as order_id proxy
        # Manual paste if no stock
        stock = await available_stock(product)
        if stock <= 0 or product.delivery_type.value == "manual":
            await state.set_state(AdminManualDelivery.waiting_credentials)
            await state.update_data(reward_id=reward.id, order_id=None)
            await callback.message.answer(
                f"✍️ الصق بيانات المكافأة للمكافأة #{reward.id}:"
            )
            await callback.answer()
            return
        # Pop one stock line into a fake order id = negative reward id won't work FK
        # Deliver reward_text / pop without order FK: read unused stock
        from app.services.crypto_box import decrypt_text
        from app.models import StockItem
        from sqlalchemy import select

        item = (
            await session.execute(
                select(StockItem)
                .where(StockItem.product_id == product.id, StockItem.used.is_(False))
                .order_by(StockItem.id)
                .limit(1)
            )
        ).scalar_one_or_none()
        if item is None:
            await callback.message.answer("لا يوجد مخزون — الصق يدوياً")
            await state.set_state(AdminManualDelivery.waiting_credentials)
            await state.update_data(reward_id=reward.id)
            await callback.answer()
            return
        item.used = True
        creds = [decrypt_text(item.content)]
        product.stock = max(0, product.stock - 1)
    elif camp and camp.reward_text:
        creds = [camp.reward_text]
    ok = await grant_reward(session, reward, credentials=creds or None, bot=bot)
    await callback.answer("تم المنح ✅" if ok else "تخطي")
    if ok:
        await callback.message.answer(f"✅ مُنحت المكافأة #{reward.id}")


@router.callback_query(F.data.startswith("admin:ref_reject:"))
async def admin_ref_reject(callback: CallbackQuery, session: AsyncSession) -> None:
    if not await _guard(callback):
        return
    from app.models import ReferralReward

    rid = int(callback.data.split(":")[-1])
    reward = await session.get(ReferralReward, rid)
    if reward and reward.status == "pending":
        reward.status = "rejected"
        await session.flush()
    await callback.answer("مرفوض")


@router.callback_query(F.data == "admin:retry_all_stuck")
async def admin_retry_all_stuck(
    callback: CallbackQuery, session: AsyncSession, bot: Bot
) -> None:
    if not await _guard(callback):
        return
    from sqlalchemy import select

    from app.handlers.payment import _deliver_and_notify, _load_order
    from app.models import Order, OrderStatus
    from app.storebat import StoreBatLowBalanceError

    result = await session.execute(
        select(Order)
        .where(Order.status == OrderStatus.PAID_AWAITING_FULFILLMENT)
        .order_by(Order.id.asc())
    )
    stuck = list(result.scalars().all())
    await callback.answer(f"معالجة {len(stuck)}…")
    done = 0
    for o in stuck:
        order = await _load_order(session, o.id)
        if order is None:
            continue
        before = order.last_error
        order.fulfillment_alerted = False
        try:
            await _deliver_and_notify(bot, session, order)
        except Exception:
            pass
        await session.refresh(order)
        if order.status == OrderStatus.DELIVERED:
            done += 1
            continue
        # Stop at first insufficient balance without extra alerts
        err = (order.last_error or "").lower()
        if "balance" in err or "insufficient" in err or "رصيد" in (order.last_error or ""):
            await callback.message.answer(
                f"⏹ توقف عند #{order.id} بسبب رصيد غير كافٍ. نجح: {done}"
            )
            return
    await callback.message.answer(f"✅ انتهت إعادة المحاولة. نجح: {done}/{len(stuck)}")


# --- Part B: custom emoji admin tools ---


@router.message(Command("emojiid"))
async def cmd_emojiid(message: Message) -> None:
    if not await _guard(message):
        return
    entities = list(message.entities or []) + list(message.caption_entities or [])
    found: list[str] = []
    text = message.text or message.caption or ""
    for ent in entities:
        if getattr(ent, "type", None) and str(ent.type).endswith("custom_emoji"):
            eid = getattr(ent, "custom_emoji_id", None)
            ch = text[ent.offset : ent.offset + ent.length] if text else "?"
            if eid:
                found.append(f"<code>{eid}</code> → {ch}")
    # Also accept reply
    if not found and message.reply_to_message:
        rt = message.reply_to_message
        text = rt.text or rt.caption or ""
        for ent in list(rt.entities or []) + list(rt.caption_entities or []):
            if getattr(ent, "type", None) and str(ent.type).endswith("custom_emoji"):
                eid = getattr(ent, "custom_emoji_id", None)
                ch = text[ent.offset : ent.offset + ent.length] if text else "?"
                if eid:
                    found.append(f"<code>{eid}</code> → {ch}")
    if not found:
        await message.answer(
            "أرسل رسالة تحتوي على إيموجي مخصّص، أو ردّ عليها بـ /emojiid"
        )
        return
    await message.answer("Custom emoji ids:\n" + "\n".join(found), parse_mode="HTML")


@router.message(Command("seticon"))
async def cmd_seticon(message: Message, session: AsyncSession) -> None:
    if not await _guard(message):
        return
    from app.ui.icons import ICON_REGISTRY, persist_binding

    parts = (message.text or "").split(maxsplit=2)
    if len(parts) < 3:
        keys = ", ".join(sorted(ICON_REGISTRY.keys()))
        await message.answer(f"الاستخدام: /seticon &lt;key&gt; &lt;emoji_id&gt;\nالمفاتيح: {keys}")
        return
    key, eid = parts[1].strip(), parts[2].strip()
    if key not in ICON_REGISTRY:
        await message.answer(f"مفتاح غير معروف: {key}")
        return
    await persist_binding(session, key, eid)
    await session.commit()
    await message.answer(f"✅ ربط <code>{key}</code> → <code>{eid}</code>", parse_mode="HTML")


@router.message(Command("icons"))
async def cmd_icons(message: Message) -> None:
    if not await _guard(message):
        return
    from app.ui.icons import icon_html, list_bindings

    lines = ["<b>Icon bindings</b>"]
    for key, (fb, eid) in sorted(list_bindings().items()):
        eid_s = eid or "—"
        lines.append(f"{icon_html(key)} <code>{key}</code> fallback={fb} id=<code>{eid_s}</code>")
    await message.answer("\n".join(lines), parse_mode="HTML")
