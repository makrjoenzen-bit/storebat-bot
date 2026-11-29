from __future__ import annotations

import logging

from aiogram import Bot, F, Router
from aiogram.fsm.context import FSMContext
from aiogram.types import CallbackQuery, Message
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import selectinload

from app.config import get_settings
from app.keyboards.shop import (
    after_delivery_admin_kb,
    admin_review_kb,
    binance_or_crypto_kb,
    retry_fulfill_kb,
    sham_cash_kb,
)
from app.models import (
    SETTING_BINANCE_PAY_ID,
    SETTING_LOW_BALANCE_ALERTED,
    SETTING_SHAM_ACCOUNT,
    SETTING_SHAM_QR_FILE_ID,
    SETTING_SYP_RATE,
    SETTING_USDT_ADDRESS,
    SETTING_USDT_NETWORK,
    Order,
    OrderStatus,
    PaymentMethod,
    Product,
)
from app.services.fulfillment import (
    ManualDeliveryRequired,
    MarginError,
    PartialDelivery,
    apply_status,
    delivery_copy_kb,
    fulfill_order,
    format_delivery_message,
    get_order,
    list_resumable_orders,
    mark_manual_delivery,
)
from app.services.state_machine import IllegalTransition
from app.money import D, dec_str
from app.services.binance_verify import verify_binance_pay
from app.services.payment_refs import (
    DuplicatePaymentRefError,
    InvalidPaymentRefError,
    allocate_unique_pay_amount,
    assert_payment_ref_unique,
    validate_payment_ref_format,
)
from app.services.pricing import money
from app.services.receipts import (
    DuplicateReceiptError,
    ReceiptFingerprint,
    assert_receipt_unique,
    extract_txn_from_pdf,
    extract_txn_number,
    sha256_bytes,
)
from app.services.low_stock import check_low_stock_alerts
from app.services.settings_svc import get_all_settings, get_setting, set_setting
from app.services.trust_channel import publish_proof
from app.services.usdt_verify import verify_usdt_transfer
from app.states import AdminManualDelivery, BuyStates
from app.storebat import StoreBatClient, StoreBatError, StoreBatLowBalanceError

logger = logging.getLogger(__name__)
router = Router(name="payment")


def _storebat_client() -> StoreBatClient | None:
    cfg = get_settings()
    if not cfg.storebat_api_key:
        return None
    return StoreBatClient(cfg.storebat_api_key, cfg.storebat_base_url)


def _require_admin(user_id: int) -> bool:
    return get_settings().is_admin(user_id)


async def _load_order(session: AsyncSession, order_id: int) -> Order | None:
    result = await session.execute(
        select(Order)
        .where(Order.id == order_id)
        .options(
            selectinload(Order.product).selectinload(Product.stock_items),
            selectinload(Order.product).selectinload(Product.bulk_prices),
        )
    )
    return result.scalar_one_or_none()


def sham_cash_card_html(account: str, amount: float, syp_rate: float) -> str:
    syp_line = ""
    if syp_rate > 0:
        syp_line = f"\n🇸🇾 ≈ <b>{int(amount * syp_rate):,} SYP</b>"
    return (
        "💚 <b>Sham Cash Payment</b>\n\n"
        f"<blockquote>"
        f"🔢 Account: <code>{account or '—'}</code>\n"
        f"💵 Amount: <b>{money(amount)}</b>{syp_line}\n"
        f"</blockquote>\n\n"
        "1️⃣ افتح تطبيق شام كاش\n"
        "2️⃣ حوّل المبلغ المطلوب\n"
        "3️⃣ اضغط ✅ تم الدفع وارفع الإيصال (PDF أو صورة)"
    )


def binance_card_html(pay_id: str, amount: float, order_id: int) -> str:
    return (
        "💛 <b>Binance Pay</b>\n\n"
        f"<blockquote>"
        f"🆔 Pay ID: <code>{pay_id or '—'}</code>\n"
        f"💵 Exact amount: <b>{amount:.6f}</b>\n"
        f"🧾 Local Order: <code>#{order_id}</code>\n"
        f"</blockquote>\n\n"
        "1. Send the exact amount via Binance Pay\n"
        "2. Copy the Order / Transaction ID\n"
        "3. Paste it here directly"
    )


def crypto_card_html(address: str, amount: float, order_id: int, network: str) -> str:
    return (
        "💎 <b>Crypto (USDT)</b>\n\n"
        f"<blockquote>"
        f"👛 Address: <code>{address or '—'}</code>\n"
        f"🌐 Network: <b>{network}</b>\n"
        f"💵 Exact amount: <b>{amount:.6f} USDT</b>\n"
        f"🧾 Local Order: <code>#{order_id}</code>\n"
        f"</blockquote>\n\n"
        "⚠️ Send the <b>exact</b> amount (unique decimals identify your order).\n"
        "1. Send USDT to the address above\n"
        "2. Copy the TXID (64 hex)\n"
        "3. Paste it here directly"
    )


@router.callback_query(F.data.startswith("pay:sham:"))
async def pay_sham(callback: CallbackQuery, session: AsyncSession) -> None:
    order_id = int(callback.data.split(":")[-1])
    order = await _load_order(session, order_id)
    if order is None or order.user_id != callback.from_user.id:
        from app.ui.stale import answer_stale

        await answer_stale(callback)
        return
    order.payment_method = PaymentMethod.SHAM_CASH
    await session.flush()
    settings = await get_all_settings(session)
    account = settings.get(SETTING_SHAM_ACCOUNT, "")
    qr = settings.get(SETTING_SHAM_QR_FILE_ID, "")
    try:
        syp_rate = float(settings.get(SETTING_SYP_RATE, "0") or 0)
    except ValueError:
        syp_rate = 0.0
    text = sham_cash_card_html(account, order.total, syp_rate)
    kb = sham_cash_kb(order.id, account)
    if qr:
        await callback.message.delete()
        await callback.message.answer_photo(
            qr, caption=text, reply_markup=kb, parse_mode="HTML"
        )
    else:
        await callback.message.edit_text(text, reply_markup=kb, parse_mode="HTML")
    await callback.answer()


@router.callback_query(F.data.startswith("pay:sham_upload:"))
async def pay_sham_upload(
    callback: CallbackQuery, session: AsyncSession, state: FSMContext
) -> None:
    order_id = int(callback.data.split(":")[-1])
    order = await session.get(Order, order_id)
    if order is None or order.user_id != callback.from_user.id:
        from app.ui.stale import answer_stale

        await answer_stale(callback)
        return
    try:
        apply_status(order, OrderStatus.AWAITING_RECEIPT)
    except Exception:
        order.status = OrderStatus.AWAITING_RECEIPT
    order.payment_method = PaymentMethod.SHAM_CASH
    await session.flush()
    await state.set_state(BuyStates.sham_waiting_receipt)
    await state.update_data(order_id=order_id)
    await callback.message.answer("📎 أرسل إيصال الدفع الآن (PDF أو صورة Screenshot).")
    await callback.answer()


@router.message(BuyStates.sham_waiting_receipt, F.photo | F.document)
@router.message(F.photo | F.document)
async def on_sham_receipt(
    message: Message,
    session: AsyncSession,
    state: FSMContext,
    bot: Bot,
) -> None:
    """Accept receipts from FSM or DB-derived AWAITING_RECEIPT / sham wait after restart."""
    from app.services.receipt_validate import validate_receipt_message

    data = await state.get_data()
    order_id = data.get("order_id")
    current = await state.get_state()
    # DB-derived: find latest order awaiting receipt for this user
    if not order_id:
        result = await session.execute(
            select(Order)
            .where(
                Order.user_id == message.from_user.id,
                Order.status.in_(
                    [OrderStatus.AWAITING_RECEIPT, OrderStatus.AWAITING_PAYMENT]
                ),
                Order.payment_method == PaymentMethod.SHAM_CASH,
            )
            .order_by(Order.id.desc())
            .limit(1)
        )
        pending = result.scalar_one_or_none()
        if pending is None:
            # No order awaiting receipt — friendly rejection (not silent)
            from app.config import get_settings as _gs

            if not _gs().is_admin(message.from_user.id):
                await message.answer(
                    "لا يوجد طلب بانتظار إيصال حالياً. ابدأ شراءً جديداً من المتجر 🛒"
                )
            return
        order_id = pending.id

    order = await _load_order(session, int(order_id))
    if order is None or order.user_id != message.from_user.id:
        await state.clear()
        await message.answer("الطلب غير موجود.")
        return

    check = validate_receipt_message(message)
    if not check.ok:
        await message.answer(f"❌ {check.reason}")
        return

    file_id = None
    file_unique_id = None
    receipt_type = None
    sha = None
    caption_or_name = message.caption or ""

    if message.photo:
        photo = message.photo[-1]
        file_id = photo.file_id
        file_unique_id = photo.file_unique_id
        receipt_type = "photo"
    elif message.document:
        doc = message.document
        file_id = doc.file_id
        file_unique_id = doc.file_unique_id
        receipt_type = "document"
        caption_or_name = f"{caption_or_name} {doc.file_name or ''}"
        try:
            buf = await bot.download(doc)
            raw = buf.read() if hasattr(buf, "read") else bytes(buf)
            sha = sha256_bytes(raw)
            pdf_txn = extract_txn_from_pdf(raw)
            if pdf_txn:
                caption_or_name = f"{caption_or_name} {pdf_txn}"
        except Exception:
            logger.exception("Failed to download PDF for hashing")
            await message.answer("❌ تعذر قراءة ملف الإيصال. أعد الإرسال.")
            return

    txn = extract_txn_number(caption_or_name, message.text)
    fp = ReceiptFingerprint(
        file_id=file_id or "",
        file_unique_id=file_unique_id,
        sha256=sha,
        txn_number=txn,
        receipt_type=receipt_type or "document",
    )

    try:
        await assert_receipt_unique(session, fp, exclude_order_id=order.id)
    except DuplicateReceiptError as exc:
        await state.clear()
        await message.answer(
            f"❌ هذا الإيصال مستخدم مسبقاً (طلب #{exc.existing_order_id}). "
            "أرسل إيصالاً جديداً غير مكرر."
        )
        return

    await state.clear()
    order.receipt_file_id = file_id
    order.receipt_file_unique_id = file_unique_id
    order.receipt_sha256 = sha
    order.receipt_txn_number = txn
    order.receipt_type = receipt_type
    try:
        apply_status(order, OrderStatus.SHAM_PENDING_REVIEW)
    except Exception:
        order.status = OrderStatus.SHAM_PENDING_REVIEW
    order.payment_method = PaymentMethod.SHAM_CASH
    await session.flush()

    await message.answer(
        "تم استلام إيصال الدفع بنجاح ✅\n"
        "طلبك قيد المراجعة والتحضير حالياً، يحتاج من 30 دقيقة إلى ساعة ليقبله الأدمن. "
        "نعتذر عن أي تأخير بسبب الضغط 🙏"
    )

    cfg = get_settings()
    product_name = order.product.name if order.product else "?"
    from app.models import User
    from app.services.users import customer_block_html, upsert_user

    cust, _ = await upsert_user(
        session,
        telegram_id=message.from_user.id,
        username=message.from_user.username,
        first_name=message.from_user.first_name,
        last_name=message.from_user.last_name,
    )
    caption = (
        f"🧾 <b>Sham Cash Review</b>\n"
        f"⚠️ تأكد من وصول المبلغ في تطبيق شام كاش قبل القبول\n"
        f"{customer_block_html(cust, order_id=order.id)}\n"
        f"Product: {product_name} × {order.quantity}\n"
        f"Total: <b>{money(order.total)}</b>\n"
        f"Txn: <code>{txn or '—'}</code>\n"
        f"SHA: <code>{(sha or '—')[:16]}…</code>"
    )
    kb = admin_review_kb(order.id)
    for admin_id in cfg.admin_ids:
        try:
            if receipt_type == "photo":
                await bot.send_photo(
                    admin_id, file_id, caption=caption, reply_markup=kb, parse_mode="HTML"
                )
            else:
                await bot.send_document(
                    admin_id, file_id, caption=caption, reply_markup=kb, parse_mode="HTML"
                )
        except Exception:
            logger.exception("Failed to notify admin %s", admin_id)


@router.message(F.sticker | F.voice | F.video | F.video_note | F.animation)
async def on_sham_receipt_wrong_media(
    message: Message, session: AsyncSession, state: FSMContext
) -> None:
    """Reject stickers/voice/video when user is in receipt-capture flow."""
    from app.services.receipt_validate import validate_receipt_message

    data = await state.get_data()
    current = await state.get_state()
    awaiting = bool(data.get("order_id")) or (
        current and "sham_waiting" in (current or "")
    )
    if not awaiting:
        result = await session.execute(
            select(Order)
            .where(
                Order.user_id == message.from_user.id,
                Order.status.in_(
                    [OrderStatus.AWAITING_RECEIPT, OrderStatus.AWAITING_PAYMENT]
                ),
                Order.payment_method == PaymentMethod.SHAM_CASH,
            )
            .limit(1)
        )
        awaiting = result.scalar_one_or_none() is not None
    if not awaiting:
        return
    check = validate_receipt_message(message)
    await message.answer(f"❌ {check.reason or 'نوع الملف غير مدعوم.'}")


@router.callback_query(F.data.startswith("pay:binance:"))
async def pay_binance(callback: CallbackQuery, session: AsyncSession, state: FSMContext) -> None:
    order_id = int(callback.data.split(":")[-1])
    order = await _load_order(session, order_id)
    if order is None or order.user_id != callback.from_user.id:
        from app.ui.stale import answer_stale

        await answer_stale(callback)
        return
    order.payment_method = PaymentMethod.BINANCE
    order.expected_pay_amount = float(
        await allocate_unique_pay_amount(session, D(order.total), order.id)
    )
    await session.flush()
    settings = await get_all_settings(session)
    pay_id = settings.get(SETTING_BINANCE_PAY_ID, "")
    amount = D(order.expected_pay_amount or order.total)
    text = binance_card_html(pay_id, float(amount), order.id)
    kb = binance_or_crypto_kb(order.id, pay_id, "binance")
    await state.set_state(BuyStates.binance_waiting_ref)
    await state.update_data(order_id=order.id)
    await callback.message.edit_text(text, reply_markup=kb, parse_mode="HTML")
    await callback.answer()


@router.callback_query(F.data.startswith("pay:crypto:"))
async def pay_crypto(callback: CallbackQuery, session: AsyncSession, state: FSMContext) -> None:
    order_id = int(callback.data.split(":")[-1])
    order = await _load_order(session, order_id)
    if order is None or order.user_id != callback.from_user.id:
        from app.ui.stale import answer_stale

        await answer_stale(callback)
        return
    order.payment_method = PaymentMethod.CRYPTO
    order.expected_pay_amount = float(
        await allocate_unique_pay_amount(session, D(order.total), order.id)
    )
    await session.flush()
    settings = await get_all_settings(session)
    cfg = get_settings()
    address = settings.get(SETTING_USDT_ADDRESS, "")
    network = settings.get(SETTING_USDT_NETWORK) or cfg.usdt_network or "TRC20"
    amount = float(D(order.expected_pay_amount or order.total))
    text = crypto_card_html(address, amount, order.id, network)
    kb = binance_or_crypto_kb(order.id, address, "crypto")
    await state.set_state(BuyStates.crypto_waiting_ref)
    await state.update_data(order_id=order.id)
    await callback.message.edit_text(text, reply_markup=kb, parse_mode="HTML")
    await callback.answer()


@router.callback_query(F.data.startswith("pay:help_txid:"))
async def pay_help_txid(callback: CallbackQuery) -> None:
    await callback.answer(
        "Open Binance / wallet history → copy Order ID or TXID → paste it here.",
        show_alert=True,
    )


async def resolve_paste_ref_verification(
    *,
    state_name: str | None,
    payment_ref: str,
    amount,
    expected_address: str = "",
    expected_pay_id: str = "",
    network: str = "TRC20",
    binance_api_key: str = "",
    binance_api_secret: str = "",
    usdt_api_key: str = "",
    usdt_min_confirmations: int = 19,
) -> bool:
    """
    Return True ONLY when a live verification API confirms the payment.
    Empty BINANCE_API_KEY / USDT_API_KEY => False (admin review, never auto-deliver).
    """
    if state_name and "crypto" in state_name:
        result = await verify_usdt_transfer(
            txid=payment_ref,
            expected_address=expected_address,
            expected_amount=D(amount),
            network=network,
            api_key=usdt_api_key,
            min_confirmations=usdt_min_confirmations,
        )
        return result.ok
    if state_name and "binance" in state_name:
        result = await verify_binance_pay(
            order_ref=payment_ref,
            expected_amount=D(amount),
            expected_pay_id=expected_pay_id,
            api_key=binance_api_key,
            api_secret=binance_api_secret,
        )
        return result.ok
    return False


def paste_ref_admin_review_html(
    order: Order,
    ref: str,
    username: str | None,
    *,
    expired: bool = False,
    extra_tag: str = "",
    customer_html: str = "",
) -> str:
    method = order.payment_method.value if order.payment_method else "payment"
    icon = "💛" if method == "binance" else "💎"
    product_name = order.product.name if order.product else "?"
    pay_amt = D(order.expected_pay_amount or order.total)
    tags = []
    if expired:
        tags.append("⚠️ <b>طلب منتهي</b>")
    if extra_tag:
        tags.append(extra_tag)
    tag = ("\n".join(tags) + "\n") if tags else ""
    supplier = ""
    if order.product and order.product.supplier_name:
        supplier = f"\n🏪 Supplier (admin only): <code>{order.product.supplier_name}</code>"
    cust = customer_html or (
        f"User: @{username or '—'} (<code>{order.user_id}</code>)\n"
        f"Order <b>#{order.id}</b>"
    )
    return (
        f"{tag}{icon} <b>Payment Review ({method})</b>\n"
        f"{cust}\n"
        f"Product: {product_name} × {order.quantity}\n"
        f"Expected: <b>{dec_str(pay_amt)}</b>\n"
        f"Ref / TxID: <code>{ref}</code>"
        f"{supplier}"
    )


@router.message(BuyStates.binance_waiting_ref)
@router.message(BuyStates.crypto_waiting_ref)
async def on_payment_ref(
    message: Message,
    session: AsyncSession,
    state: FSMContext,
    bot: Bot,
) -> None:
    data = await state.get_data()
    order_id = data.get("order_id")
    current = await state.get_state()
    order = await _load_order(session, int(order_id))
    if order is None or order.user_id != message.from_user.id:
        await state.clear()
        await message.answer("Order not found.")
        return

    method = "crypto" if current and "crypto" in current else "binance"
    raw_ref = (message.text or "").strip()
    try:
        ref = validate_payment_ref_format(raw_ref, method=method)
        await assert_payment_ref_unique(session, ref, exclude_order_id=order.id)
    except InvalidPaymentRefError as exc:
        await message.answer(f"❌ {exc}")
        return
    except DuplicatePaymentRefError as exc:
        await state.clear()
        await message.answer(
            f"❌ هذا المرجع مستخدم مسبقاً (طلب #{exc.existing_order_id})."
        )
        return

    await state.clear()
    order.payment_ref = ref
    if order.expected_pay_amount is None:
        order.expected_pay_amount = float(
            await allocate_unique_pay_amount(session, D(order.total), order.id)
        )
    await session.flush()

    cfg = get_settings()
    settings = await get_all_settings(session)
    is_expired = order.status == OrderStatus.EXPIRED
    amount = D(order.expected_pay_amount or order.total)
    extra_tag = ""
    verified = False
    reject_reason = ""

    if not is_expired:
        if current and "crypto" in current:
            usdt = await verify_usdt_transfer(
                txid=ref,
                expected_address=settings.get(SETTING_USDT_ADDRESS, ""),
                expected_amount=amount,
                network=settings.get(SETTING_USDT_NETWORK) or cfg.usdt_network,
                api_key=cfg.usdt_api_key,
                min_confirmations=cfg.usdt_min_confirmations,
                underpay_tolerance=cfg.usdt_underpay_tolerance,
            )
            verified = usdt.ok
            if usdt.amount_tag:
                extra_tag = usdt.amount_tag
            if (not usdt.ok) and (not usdt.pending_admin) and (not usdt.pending):
                reject_reason = usdt.reason
        elif current and "binance" in current:
            bn = await verify_binance_pay(
                order_ref=ref,
                expected_amount=amount,
                expected_pay_id=settings.get(SETTING_BINANCE_PAY_ID, ""),
                api_key=cfg.binance_api_key,
                api_secret=cfg.binance_api_secret,
                order_created_ms=int(order.created_at.timestamp() * 1000)
                if order.created_at
                else None,
            )
            verified = bn.ok
            if "مبلغ مختلف" in (bn.reason or ""):
                extra_tag = "⚠️ مبلغ مختلف"
            if (not bn.ok) and (not bn.pending_admin) and "mismatch" in bn.reason.lower():
                reject_reason = bn.reason

    if reject_reason and not is_expired and not extra_tag:
        try:
            apply_status(order, OrderStatus.REJECTED)
        except IllegalTransition:
            order.status = OrderStatus.REJECTED
        await session.flush()
        await message.answer(f"❌ لم يتم قبول الدفع: {reject_reason}")
        return

    # Expired / uncertain / amount mismatch => admin (never auto-deliver)
    if is_expired or not verified or extra_tag:
        caption = paste_ref_admin_review_html(
            order,
            ref,
            message.from_user.username if message.from_user else None,
            expired=is_expired,
            extra_tag=extra_tag,
        )
        kb = admin_review_kb(order.id)
        for admin_id in cfg.admin_ids:
            try:
                await bot.send_message(
                    admin_id, caption, parse_mode="HTML", reply_markup=kb
                )
            except Exception:
                logger.exception("admin notify failed")
        await message.answer(
            "تم استلام بيانات الدفع بنجاح ✅\n"
            "طلبك قيد المراجعة حالياً، يحتاج موافقة الأدمن قبل التسليم."
        )
        return

    await message.answer("⏳ تم التحقق من الدفع — جاري التسليم…")
    await _deliver_and_notify(bot, session, order)


async def _deliver_and_notify(bot: Bot, session: AsyncSession, order: Order) -> None:
    if order.status == OrderStatus.DELIVERED:
        return

    client = _storebat_client()
    cfg = get_settings()
    credentials: list[str] = []
    try:
        credentials = await fulfill_order(session, order, client)
    except ManualDeliveryRequired:
        from aiogram.types import InlineKeyboardButton, InlineKeyboardMarkup

        await bot.send_message(
            order.user_id,
            f"⏳ الطلب #{order.id} مقبول. بانتظار التسليم اليدوي من الأدمن.",
        )
        kb = InlineKeyboardMarkup(
            inline_keyboard=[
                [
                    InlineKeyboardButton(
                        text="✍️ Paste credentials",
                        callback_data=f"admin:manual_del:{order.id}",
                    )
                ]
            ]
        )
        for admin_id in cfg.admin_ids:
            try:
                await bot.send_message(
                    admin_id,
                    f"✍️ Manual delivery needed for order #{order.id}.",
                    reply_markup=kb,
                )
            except Exception:
                logger.exception("Failed to ask admin %s for manual delivery", admin_id)
        return
    except PartialDelivery as exc:
        try:
            await bot.send_message(
                order.user_id,
                format_delivery_message(order, exc.credentials),
                parse_mode="HTML",
                reply_markup=delivery_copy_kb(exc.credentials),
            )
        except Exception:
            pass
        if not order.fulfillment_alerted:
            order.fulfillment_alerted = True
            for admin_id in cfg.admin_ids:
                try:
                    await bot.send_message(
                        admin_id,
                        f"⚠️ تسليم جزئي للطلب #{order.id} — ناقص {exc.missing}\n"
                        f"🔄 إعادة محاولة للمتبقي",
                        reply_markup=retry_fulfill_kb(order.id),
                    )
                except Exception:
                    pass
            await session.flush()
        return
    except (StoreBatLowBalanceError, MarginError, StoreBatError, Exception) as exc:
        if order.status != OrderStatus.PAID_AWAITING_FULFILLMENT:
            try:
                apply_status(order, OrderStatus.PAID_AWAITING_FULFILLMENT)
            except Exception:
                order.status = OrderStatus.PAID_AWAITING_FULFILLMENT
            order.last_error = str(exc)
            await session.flush()

        is_balance = isinstance(exc, StoreBatLowBalanceError)
        is_margin = isinstance(exc, MarginError)
        if is_balance:
            already = await get_setting(session, SETTING_LOW_BALANCE_ALERTED, "0")
            if already != "1":
                for admin_id in cfg.admin_ids:
                    try:
                        await bot.send_message(
                            admin_id,
                            "⚠️ رصيد StoreBat منخفض — عبّئ المحفظة.",
                        )
                    except Exception:
                        pass
                await set_setting(session, SETTING_LOW_BALANCE_ALERTED, "1")
        if is_margin and not order.margin_alerted:
            order.margin_alerted = True
            for admin_id in cfg.admin_ids:
                try:
                    await bot.send_message(
                        admin_id,
                        f"🚫 Margin guard: order #{order.id} blocked.\n"
                        f"<code>{order.last_error}</code>",
                        parse_mode="HTML",
                    )
                except Exception:
                    pass
            await session.flush()

        if not order.fulfillment_alerted:
            order.fulfillment_alerted = True
            reason = order.last_error or str(exc)
            from aiogram.types import InlineKeyboardButton, InlineKeyboardMarkup

            from app.models import User
            from app.services.users import customer_block_html

            cust = await session.get(User, order.user_id)
            balance_line = (
                "\n⚠️ رصيد StoreBat غير كافٍ — اشحن الرصيد ثم اضغط ✅ شراء الآن"
                if is_balance
                else ""
            )
            rows = retry_fulfill_kb(order.id).inline_keyboard
            rows.append(
                [
                    InlineKeyboardButton(
                        text="🏷 FAILED_REFUNDABLE",
                        callback_data=f"admin:mark_refundable:{order.id}",
                    )
                ]
            )
            kb = InlineKeyboardMarkup(inline_keyboard=rows)
            for admin_id in cfg.admin_ids:
                try:
                    await bot.send_message(
                        admin_id,
                        f"⚠️ الطلب #{order.id} مدفوع لكن التسليم معلّق.\n"
                        f"{customer_block_html(cust, user_id=order.user_id, order_id=order.id)}"
                        f"{balance_line}\n"
                        f"السبب: <code>{reason}</code>",
                        parse_mode="HTML",
                        reply_markup=kb,
                    )
                except Exception:
                    pass
            await session.flush()

        try:
            await bot.send_message(
                order.user_id,
                cfg.order_eta_text
                if is_balance
                else f"⏳ طلبك #{order.id} قيد التحضير حالياً. سنُعلمك فور اكتمال التسليم.",
            )
        except Exception:
            pass
        return
    finally:
        if client:
            await client.aclose()

    if order.coupon_id:
        from app.services.coupons import consume_coupon_use

        await consume_coupon_use(
            session, order.coupon_id, user_id=order.user_id, order_id=order.id
        )

    from app.telegram_safe import safe_send_message

    delivered_ok = await safe_send_message(
        bot,
        order.user_id,
        format_delivery_message(order, credentials),
        parse_mode="HTML",
        reply_markup=delivery_copy_kb(credentials),
    )
    if not delivered_ok:
        # User blocked bot — credentials stay in /orders; alert admin once
        order.last_error = (order.last_error or "") + "|blocked_on_delivery"
        await session.flush()
    # Auto proof card (idempotent)
    try:
        from app.services.trust_channel import maybe_auto_publish_proof

        await maybe_auto_publish_proof(bot, session, order)
    except Exception:
        logger.exception("auto proof failed")

    # Referral qualification on deliver
    try:
        from app.models import User
        from app.services.referrals import on_invitee_qualified

        invitee = await session.get(User, order.user_id)
        if invitee:
            await on_invitee_qualified(session, invitee, bot=bot)
    except Exception:
        logger.exception("referral qualify hook failed")

    if order.product_id:
        async def _n(aid: int, text: str) -> None:
            await bot.send_message(aid, text, parse_mode="HTML")

        await check_low_stock_alerts(
            session, cfg.admin_ids, _n, product_id=order.product_id
        )
    from app.models import User
    from app.services.users import customer_block_html

    cust = await session.get(User, order.user_id)
    for admin_id in cfg.admin_ids:
        try:
            await bot.send_message(
                admin_id,
                f"✅ تم التسليم\n{customer_block_html(cust, user_id=order.user_id, order_id=order.id)}",
                reply_markup=after_delivery_admin_kb(order.id),
                parse_mode="HTML",
            )
        except Exception:
            pass


@router.callback_query(F.data.startswith("admin:approve:"))
async def admin_approve(callback: CallbackQuery, session: AsyncSession, bot: Bot) -> None:
    if not _require_admin(callback.from_user.id):
        await callback.answer("Admins only", show_alert=True)
        return
    order_id = int(callback.data.split(":")[-1])
    order = await _load_order(session, order_id)
    if order is None:
        from app.ui.stale import answer_stale

        await answer_stale(callback)
        return
    if order.status == OrderStatus.DELIVERED:
        await callback.answer("Already delivered", show_alert=True)
        return
    if order.status == OrderStatus.BUYING:
        await callback.answer("Fulfillment already in progress", show_alert=True)
        return
    # Normalize to paid-awaiting before fulfill (idempotent double-approve safe)
    if order.status in {
        OrderStatus.SHAM_PENDING_REVIEW,
        OrderStatus.AWAITING_PAYMENT,
        OrderStatus.AWAITING_RECEIPT,
        OrderStatus.EXPIRED,
        OrderStatus.FAILED,
    }:
        try:
            apply_status(order, OrderStatus.PAID_AWAITING_FULFILLMENT)
            await session.flush()
        except Exception:
            order.status = OrderStatus.PAID_AWAITING_FULFILLMENT
            await session.flush()
    order.fulfillment_alerted = False
    await callback.answer("Approving…")
    await callback.message.answer(f"⏳ Fulfilling order #{order.id}…")
    await _deliver_and_notify(bot, session, order)


@router.callback_query(F.data.startswith("admin:retry_fulfill:"))
async def admin_retry_fulfill(
    callback: CallbackQuery, session: AsyncSession, bot: Bot
) -> None:
    if not _require_admin(callback.from_user.id):
        await callback.answer("Admins only", show_alert=True)
        return
    order_id = int(callback.data.split(":")[-1])
    order = await _load_order(session, order_id)
    if order is None:
        from app.ui.stale import answer_stale

        await answer_stale(callback)
        return
    if order.status == OrderStatus.DELIVERED:
        await callback.answer("Already delivered", show_alert=True)
        return
    if order.status not in {
        OrderStatus.PAID_AWAITING_FULFILLMENT,
        OrderStatus.BUYING,
        OrderStatus.POLLING,
        OrderStatus.SHAM_PENDING_REVIEW,
        OrderStatus.AWAITING_PAYMENT,
    }:
        from app.ui.stale import answer_stale

        await answer_stale(callback)
        return
    # Reset BUYING stuck state so retry can proceed
    if order.status == OrderStatus.BUYING:
        order.status = OrderStatus.PAID_AWAITING_FULFILLMENT
        await session.flush()
    await callback.answer("Retrying…")
    await _deliver_and_notify(bot, session, order)


@router.callback_query(F.data.startswith("admin:reject:"))
async def admin_reject(callback: CallbackQuery, session: AsyncSession, bot: Bot) -> None:
    if not _require_admin(callback.from_user.id):
        await callback.answer("Admins only", show_alert=True)
        return
    order_id = int(callback.data.split(":")[-1])
    order = await session.get(Order, order_id)
    if order is None:
        from app.ui.stale import answer_stale

        await answer_stale(callback)
        return
    if order.status == OrderStatus.REJECTED:
        await callback.answer("Already rejected", show_alert=True)
        return
    if order.status == OrderStatus.DELIVERED:
        await callback.answer("Already delivered", show_alert=True)
        return
    # Atomic reject: only if still rejectable
    from sqlalchemy import text as _text

    result = await session.execute(
        _text(
            "UPDATE orders SET status = :rej WHERE id = :oid AND status NOT IN (:del, :rej2)"
        ),
        {
            "rej": OrderStatus.REJECTED.name,
            "oid": order_id,
            "del": OrderStatus.DELIVERED.name,
            "rej2": OrderStatus.REJECTED.name,
        },
    )
    if result.rowcount != 1:
        await session.refresh(order)
        await callback.answer("Already processed", show_alert=True)
        return
    order.status = OrderStatus.REJECTED
    await session.flush()
    try:
        await bot.send_message(
            order.user_id,
            f"❌ تم رفض إيصال الدفع لطلب #{order.id}. تواصل مع الدعم إن لزم.",
        )
    except Exception:
        pass
    await callback.answer("Rejected")
    await callback.message.answer(f"Order #{order.id} rejected.")


@router.callback_query(F.data.startswith("admin:mark_refundable:"))
async def admin_mark_refundable(
    callback: CallbackQuery, session: AsyncSession, bot: Bot
) -> None:
    if not _require_admin(callback.from_user.id):
        await callback.answer("Admins only", show_alert=True)
        return
    order_id = int(callback.data.split(":")[-1])
    order = await session.get(Order, order_id)
    if order is None:
        from app.ui.stale import answer_stale

        await answer_stale(callback)
        return
    if order.status == OrderStatus.FAILED_REFUNDABLE:
        await callback.answer("Already marked", show_alert=True)
        return
    try:
        apply_status(order, OrderStatus.FAILED_REFUNDABLE)
    except Exception:
        order.status = OrderStatus.FAILED_REFUNDABLE
    await session.flush()
    await callback.answer("Marked FAILED_REFUNDABLE")
    await callback.message.answer(
        f"↩️ Order #{order.id} marked FAILED_REFUNDABLE — refund customer manually."
    )
    try:
        await bot.send_message(
            order.user_id,
            f"↩️ طلبك #{order.id} بانتظار استرجاع المبلغ يدوياً من الأدمن.",
        )
    except Exception:
        pass


@router.callback_query(F.data.startswith("admin:trust_proof:"))
async def admin_trust_proof(callback: CallbackQuery, session: AsyncSession, bot: Bot) -> None:
    if not _require_admin(callback.from_user.id):
        await callback.answer("Admins only", show_alert=True)
        return
    order_id = int(callback.data.split(":")[-1])
    order = await get_order(session, order_id)
    if order is None or order.status != OrderStatus.DELIVERED:
        from app.ui.stale import answer_stale

        await answer_stale(callback)
        return
    if order.trust_posted:
        await callback.answer("Already posted", show_alert=True)
        return
    msg_id = await publish_proof(bot, session, order)
    if msg_id is None:
        await callback.answer("Trust channel not configured", show_alert=True)
        return
    await callback.answer("Posted ✅")


@router.callback_query(F.data.startswith("admin:manual_del:"))
async def admin_manual_start(callback: CallbackQuery, state: FSMContext) -> None:
    if not _require_admin(callback.from_user.id):
        await callback.answer("Admins only", show_alert=True)
        return
    order_id = int(callback.data.split(":")[-1])
    await state.set_state(AdminManualDelivery.waiting_credentials)
    await state.update_data(order_id=order_id)
    await callback.message.answer(f"✍️ Paste credentials for order #{order_id}:")
    await callback.answer()


@router.message(AdminManualDelivery.waiting_credentials)
async def admin_manual_paste(
    message: Message, session: AsyncSession, state: FSMContext, bot: Bot
) -> None:
    if not _require_admin(message.from_user.id):
        return
    data = await state.get_data()
    await state.clear()
    order = await _load_order(session, int(data["order_id"]))
    if order is None:
        await message.answer("Order missing")
        return
    credentials = await mark_manual_delivery(session, order, message.text or "")
    await bot.send_message(
        order.user_id,
        format_delivery_message(order, credentials),
        parse_mode="HTML",
    )
    await message.answer(
        f"✅ Delivered order #{order.id}",
        reply_markup=after_delivery_admin_kb(order.id),
    )


async def resume_stuck_orders(bot: Bot) -> None:
    """On boot: re-queue PAID_AWAITING_FULFILLMENT / BUYING / POLLING for admin retry."""
    from app.db import SessionLocal

    cfg = get_settings()
    async with SessionLocal() as session:
        stuck = await list_resumable_orders(session)
        for order in stuck:
            if order.status == OrderStatus.POLLING and order.remote_order_id:
                client = _storebat_client()
                if client is None:
                    order.status = OrderStatus.PAID_AWAITING_FULFILLMENT
                    order.last_error = "StoreBat client missing on resume"
                    continue
                try:
                    waited = await client.wait_until_delivered(order.remote_order_id)
                    if waited.delivery:
                        from app.services.crypto_box import encrypt_text

                        order.delivery_payload = encrypt_text("\n".join(waited.delivery))
                        order.status = OrderStatus.DELIVERED
                        try:
                            await bot.send_message(
                                order.user_id,
                                format_delivery_message(order, waited.delivery),
                                parse_mode="HTML",
                            )
                        except Exception:
                            logger.exception("resume deliver notify failed")
                        continue
                except Exception as exc:
                    order.status = OrderStatus.PAID_AWAITING_FULFILLMENT
                    order.last_error = f"resume poll: {exc}"
                finally:
                    await client.aclose()

            if order.status in {
                OrderStatus.BUYING,
                OrderStatus.PAID_AWAITING_FULFILLMENT,
            }:
                if order.status == OrderStatus.BUYING:
                    order.status = OrderStatus.PAID_AWAITING_FULFILLMENT
                for admin_id in cfg.admin_ids:
                    try:
                        await bot.send_message(
                            admin_id,
                            f"🔁 Resumed stuck order #{order.id} "
                            f"({order.status.value})\n"
                            f"Error: <code>{order.last_error or '—'}</code>",
                            parse_mode="HTML",
                            reply_markup=retry_fulfill_kb(order.id),
                        )
                    except Exception:
                        logger.exception("resume admin notify failed")
        await session.commit()
