from __future__ import annotations

import uuid

from aiogram import F, Router
from aiogram.fsm.context import FSMContext
from aiogram.types import CallbackQuery, Message
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from aiogram.types import InlineKeyboardButton, InlineKeyboardMarkup

from app.config import get_settings
from app.keyboards.shop import confirm_kb, payment_methods_kb, product_card_kb, shop_list_kb
from app.models import SETTING_SUPPORT_USERNAME, Coupon, Order, OrderStatus
from app.services.catalog import (
    available_stock,
    get_product,
    list_categories,
    list_visible_products,
)
from app.services.coupons import CouponError, validate_coupon_for_user
from app.services.pricing import calculate_total, clamp_qty
from app.services.settings_svc import enabled_payment_methods, get_all_settings
from app.services.trust_channel import (
    confirm_purchase_html,
    payment_methods_html,
    product_card_html,
)
from app.states import BuyStates

router = Router(name="shop")


def _shop_nav_kb(
    products: list[tuple[int, str, float]],
    categories: list[str],
) -> InlineKeyboardMarkup:
    rows = shop_list_kb(products).inline_keyboard
    cat_row: list[InlineKeyboardButton] = []
    for cat in categories[:6]:
        cat_row.append(
            InlineKeyboardButton(text=f"🗂 {cat}", callback_data=f"shop:cat:{cat[:40]}")
        )
    if cat_row:
        rows.insert(0, cat_row)
    rows.append(
        [
            InlineKeyboardButton(text="🔎 بحث", callback_data="shop:search"),
            InlineKeyboardButton(text="📋 الكل", callback_data="shop:list"),
        ]
    )
    return InlineKeyboardMarkup(inline_keyboard=rows)


async def show_shop_list(
    target: Message | CallbackQuery,
    session: AsyncSession,
    *,
    category: str | None = None,
    search: str | None = None,
) -> None:
    products = await list_visible_products(
        session, category=category, search=search
    )
    items = [(p.id, p.name, p.price) for p in products]
    categories = await list_categories(session)
    text = "🛒 <b>المتجر</b>\nاختر منتجاً:" if items else "🛒 المتجر فارغ حالياً."
    if category:
        text = f"🗂 <b>{category}</b>\n" + text
    if search:
        text = f"🔎 نتائج «{search}»\n" + text
    kb = _shop_nav_kb(items, categories if not category and not search else [])
    if isinstance(target, CallbackQuery):
        await target.message.edit_text(text, reply_markup=kb, parse_mode="HTML")
        await target.answer()
    else:
        await target.answer(text, reply_markup=kb, parse_mode="HTML")


async def show_product_card(
    target: Message | CallbackQuery,
    session: AsyncSession,
    product_id: int,
) -> None:
    product = await get_product(session, product_id)
    if product is None or not product.visible:
        msg = "Product not found."
        if isinstance(target, CallbackQuery):
            await target.answer(msg, show_alert=True)
        else:
            await target.answer(msg)
        return
    stock = await available_stock(product)
    text = product_card_html(product, stock)
    kb = product_card_kb(product.id, product.price, stock=stock)
    if isinstance(target, CallbackQuery):
        await target.message.edit_text(text, reply_markup=kb, parse_mode="HTML")
        await target.answer()
    else:
        await target.answer(text, reply_markup=kb, parse_mode="HTML")


async def _get_or_create_draft(
    session: AsyncSession,
    user_id: int,
    username: str | None,
    product_id: int,
) -> Order | None:
    product = await get_product(session, product_id)
    if product is None or not product.visible:
        return None
    stock = await available_stock(product)
    if stock <= 0:
        return None
    breakdown = calculate_total(product, 1)
    order = Order(
        user_id=user_id,
        username=username,
        product_id=product.id,
        quantity=1,
        unit_price=float(breakdown.unit_price),
        total=float(breakdown.total),
        status=OrderStatus.DRAFT,
        idempotency_key=str(uuid.uuid4()),
    )
    session.add(order)
    await session.flush()
    order.product = product
    return order


async def show_confirm(
    target: Message | CallbackQuery,
    session: AsyncSession,
    order: Order,
) -> None:
    product = order.product or await get_product(session, order.product_id)
    if product is None:
        return
    stock = await available_stock(product)
    coupon = None
    if order.coupon_id:
        coupon = await session.get(Coupon, order.coupon_id)
    breakdown = calculate_total(product, order.quantity, coupon)
    order.unit_price = float(breakdown.unit_price)
    order.total = float(breakdown.total)
    await session.flush()
    text = confirm_purchase_html(
        product, order.quantity, float(breakdown.unit_price), float(breakdown.total)
    )
    kb = confirm_kb(order.id, order.quantity, float(breakdown.total), stock)
    if isinstance(target, CallbackQuery):
        await target.message.edit_text(text, reply_markup=kb, parse_mode="HTML")
        await target.answer()
    else:
        await target.answer(text, reply_markup=kb, parse_mode="HTML")


@router.callback_query(F.data == "shop:list")
async def cb_shop_list(callback: CallbackQuery, session: AsyncSession) -> None:
    await show_shop_list(callback, session)


@router.callback_query(F.data.startswith("shop:cat:"))
async def cb_shop_cat(callback: CallbackQuery, session: AsyncSession) -> None:
    cat = callback.data.split(":", 2)[-1]
    await show_shop_list(callback, session, category=cat)


@router.callback_query(F.data == "shop:search")
async def cb_shop_search(callback: CallbackQuery, state: FSMContext) -> None:
    await state.set_state(BuyStates.waiting_search)
    await callback.message.answer("🔎 أرسل اسم المنتج للبحث:")
    await callback.answer()


@router.message(BuyStates.waiting_search)
async def on_shop_search(
    message: Message, session: AsyncSession, state: FSMContext
) -> None:
    await state.clear()
    q = (message.text or "").strip()
    if not q:
        await message.answer("أدخل كلمة بحث.")
        return
    await show_shop_list(message, session, search=q)


@router.callback_query(F.data.startswith("shop:view:"))
async def cb_view_product(callback: CallbackQuery, session: AsyncSession) -> None:
    product_id = int(callback.data.split(":")[-1])
    await show_product_card(callback, session, product_id)


@router.callback_query(F.data.startswith("shop:view_order:"))
async def cb_view_from_order(callback: CallbackQuery, session: AsyncSession) -> None:
    order_id = int(callback.data.split(":")[-1])
    order = await session.get(Order, order_id)
    if order is None or order.user_id != callback.from_user.id:
        from app.ui.stale import answer_stale

        await answer_stale(callback)
        return
    await show_product_card(callback, session, order.product_id)


@router.callback_query(F.data.startswith("shop:notify:"))
async def cb_notify_me(callback: CallbackQuery, session: AsyncSession) -> None:
    from app.i18n import t
    from app.models import User
    from app.services.notify_stock import subscribe_product

    product_id = int(callback.data.split(":")[-1])
    created = await subscribe_product(session, callback.from_user.id, product_id)
    user = await session.get(User, callback.from_user.id)
    lang = (user.language if user else None) or "ar"
    await callback.answer(
        t(lang, "notify_subscribed" if created else "notify_already"),
        show_alert=True,
    )


@router.callback_query(F.data.startswith("shop:buy:"))
async def cb_buy(callback: CallbackQuery, session: AsyncSession) -> None:
    product_id = int(callback.data.split(":")[-1])
    user = callback.from_user
    order = await _get_or_create_draft(
        session, user.id, user.username, product_id
    )
    if order is None:
        await callback.answer("Out of stock", show_alert=True)
        return
    await show_confirm(callback, session, order)


@router.callback_query(F.data.startswith("shop:qty:"))
async def cb_qty(callback: CallbackQuery, session: AsyncSession) -> None:
    _, _, order_id_s, qty_s = callback.data.split(":")
    order = await session.get(Order, int(order_id_s))
    if order is None or order.user_id != callback.from_user.id:
        from app.ui.stale import answer_stale

        await answer_stale(callback)
        return
    product = await get_product(session, order.product_id)
    if product is None:
        await callback.answer("Product missing", show_alert=True)
        return
    stock = await available_stock(product)
    from app.config import get_settings as _gs
    from app.security.normalize import parse_qty

    try:
        qty = parse_qty(qty_s, stock=stock, max_qty=_gs().max_qty)
    except ValueError:
        qty = clamp_qty(int(qty_s), stock)
    order.quantity = qty
    order.product = product
    await show_confirm(callback, session, order)


@router.callback_query(F.data.startswith("shop:cancel:"))
async def cb_cancel(callback: CallbackQuery, session: AsyncSession, state: FSMContext) -> None:
    order_id = int(callback.data.split(":")[-1])
    order = await session.get(Order, order_id)
    if order is None or order.user_id != callback.from_user.id:
        from app.ui.stale import answer_stale

        await answer_stale(callback)
        return
    order.status = OrderStatus.CANCELLED
    await session.flush()
    await state.clear()
    await callback.message.edit_text("❌ Order cancelled.")
    await callback.answer()


@router.callback_query(F.data.startswith("shop:coupon:"))
async def cb_coupon(
    callback: CallbackQuery, session: AsyncSession, state: FSMContext
) -> None:
    order_id = int(callback.data.split(":")[-1])
    order = await session.get(Order, order_id)
    if order is None or order.user_id != callback.from_user.id:
        from app.ui.stale import answer_stale

        await answer_stale(callback)
        return
    await state.set_state(BuyStates.waiting_coupon)
    await state.update_data(order_id=order_id)
    await callback.message.answer("🎟️ Send coupon code:")
    await callback.answer()


@router.message(BuyStates.waiting_coupon)
async def on_coupon(message: Message, session: AsyncSession, state: FSMContext) -> None:
    data = await state.get_data()
    order_id = data.get("order_id")
    await state.clear()
    order = await session.get(Order, order_id)
    if order is None or order.user_id != message.from_user.id:
        await message.answer("Order not found.")
        return
    code = (message.text or "").strip().upper()
    result = await session.execute(select(Coupon).where(Coupon.code == code))
    coupon = result.scalar_one_or_none()
    if coupon is None:
        await message.answer("كوبون غير صالح.")
        return
    product = await get_product(session, order.product_id)
    if product is None:
        await message.answer("المنتج غير موجود.")
        return
    from app.money import D

    subtotal = calculate_total(product, order.quantity, None).subtotal
    try:
        await validate_coupon_for_user(
            session, coupon, user_id=order.user_id, subtotal=subtotal
        )
    except CouponError as exc:
        await message.answer(f"❌ {exc}")
        return
    breakdown = calculate_total(product, order.quantity, coupon)

    # Margin guard for StoreBat products: final price must stay above supplier cost.
    if product.storebat_id and product.source.value == "storebat":
        from app.storebat import StoreBatClient

        cfg = get_settings()
        if cfg.storebat_api_key:
            client = StoreBatClient(cfg.storebat_api_key, cfg.storebat_base_url)
            try:
                quote = await client.quote(int(product.storebat_id), order.quantity)
                cost = D(quote.total) if D(quote.total) > 0 else D(quote.unit_price) * order.quantity
                if D(breakdown.total) <= cost:
                    await message.answer(
                        "❌ هذا الكوبون يجعل السعر النهائي أقل من أو يساوي تكلفة المورد. "
                        "جرّب كوبوناً آخر أو أزل الخصم."
                    )
                    return
            except Exception:
                pass
            finally:
                await client.aclose()

    order.coupon_id = coupon.id
    order.coupon_code = coupon.code
    order.product = product
    order.unit_price = float(breakdown.unit_price)
    order.total = float(breakdown.total)
    await session.flush()
    from app.security.html_safe import h

    await message.answer(f"✅ تم تطبيق الكوبون <b>{h(code)}</b>.", parse_mode="HTML")
    stock = await available_stock(product)
    await message.answer(
        confirm_purchase_html(
            product, order.quantity, float(breakdown.unit_price), float(breakdown.total)
        ),
        reply_markup=confirm_kb(
            order.id, order.quantity, float(breakdown.total), stock
        ),
        parse_mode="HTML",
    )


@router.callback_query(F.data.startswith("shop:paymethods:"))
async def cb_paymethods(callback: CallbackQuery, session: AsyncSession) -> None:
    order_id = int(callback.data.split(":")[-1])
    order = await session.get(Order, order_id)
    if order is None or order.user_id != callback.from_user.id:
        from app.ui.stale import answer_stale

        await answer_stale(callback)
        return
    cfg = get_settings()
    unpaid = (
        await session.execute(
            select(Order).where(
                Order.user_id == callback.from_user.id,
                Order.status.in_(
                    [
                        OrderStatus.DRAFT,
                        OrderStatus.AWAITING_PAYMENT,
                        OrderStatus.AWAITING_RECEIPT,
                    ]
                ),
                Order.id != order.id,
            )
        )
    ).scalars().all()
    if len(list(unpaid)) >= cfg.max_unpaid_orders:
        await callback.answer(
            "لديك طلبات غير مدفوعة كثيرة — أكمل أو ألغِ أحدها.",
            show_alert=True,
        )
        return
    product = await get_product(session, order.product_id)
    coupon = await session.get(Coupon, order.coupon_id) if order.coupon_id else None
    breakdown = calculate_total(product, order.quantity, coupon)
    order.unit_price = float(breakdown.unit_price)
    order.total = float(breakdown.total)
    order.status = OrderStatus.AWAITING_PAYMENT
    await session.flush()
    enabled = await enabled_payment_methods(session)
    settings = await get_all_settings(session)
    text = payment_methods_html(float(breakdown.total))
    kb = payment_methods_kb(
        order.id,
        enabled,
        settings.get(SETTING_SUPPORT_USERNAME, "support"),
    )
    await callback.message.edit_text(text, reply_markup=kb, parse_mode="HTML")
    await callback.answer()


@router.callback_query(F.data == "noop")
async def cb_noop(callback: CallbackQuery) -> None:
    await callback.answer()
