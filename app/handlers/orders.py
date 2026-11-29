from __future__ import annotations

from aiogram import F, Router
from aiogram.filters import Command
from aiogram.types import (
    CallbackQuery,
    CopyTextButton,
    InlineKeyboardButton,
    InlineKeyboardMarkup,
    Message,
)
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import selectinload

from app.models import STATUS_LABELS_AR, Order, OrderStatus, Product
from app.services.crypto_box import decrypt_lines
from app.services.pricing import money

router = Router(name="orders")

PAGE_SIZE = 10


def _orders_list_kb(orders: list[Order], page: int, total_pages: int) -> InlineKeyboardMarkup:
    rows: list[list[InlineKeyboardButton]] = []
    for o in orders:
        label = f"#{o.id} · {money(o.total)} · {STATUS_LABELS_AR.get(o.status, o.status.value)}"
        rows.append(
            [InlineKeyboardButton(text=label, callback_data=f"myorders:view:{o.id}:{page}")]
        )
    nav: list[InlineKeyboardButton] = []
    if page > 0:
        nav.append(InlineKeyboardButton(text="◀️", callback_data=f"myorders:page:{page - 1}"))
    if page + 1 < total_pages:
        nav.append(InlineKeyboardButton(text="▶️", callback_data=f"myorders:page:{page + 1}"))
    if nav:
        rows.append(nav)
    rows.append(
        [InlineKeyboardButton(text="🛒 المتجر", callback_data="shop:list")]
    )
    return InlineKeyboardMarkup(inline_keyboard=rows or [[InlineKeyboardButton(text="—", callback_data="noop")]])


def _order_detail_kb(order: Order, page: int, credentials: list[str]) -> InlineKeyboardMarkup:
    rows: list[list[InlineKeyboardButton]] = []
    for i, line in enumerate(credentials[:8]):
        preview = line if len(line) <= 28 else line[:25] + "…"
        rows.append(
            [
                InlineKeyboardButton(
                    text=f"📋 {preview}",
                    copy_text=CopyTextButton(text=line),
                )
            ]
        )
    rows.append(
        [InlineKeyboardButton(text="↩️ رجوع", callback_data=f"myorders:page:{page}")]
    )
    return InlineKeyboardMarkup(inline_keyboard=rows)


def render_order_list_html(orders: list[Order], page: int, total: int) -> str:
    if not orders:
        return "📋 <b>طلباتي</b>\n\nلا توجد طلبات بعد."
    lines = ["📋 <b>طلباتي</b>\n"]
    for o in orders:
        name = o.product.name if o.product else "?"
        created = o.created_at.strftime("%Y-%m-%d %H:%M") if o.created_at else "—"
        status = STATUS_LABELS_AR.get(o.status, o.status.value)
        lines.append(
            f"#{o.id} — {name} × {o.quantity}\n"
            f"💰 {money(o.total)} · {status}\n"
            f"📅 {created}\n"
        )
    lines.append(f"صفحة {page + 1}")
    return "\n".join(lines)


def render_order_detail_html(order: Order, credentials: list[str]) -> str:
    name = order.product.name if order.product else "?"
    status = STATUS_LABELS_AR.get(order.status, order.status.value)
    created = order.created_at.strftime("%Y-%m-%d %H:%M") if order.created_at else "—"
    body = "\n".join(credentials) if credentials else "—"
    return (
        f"🧾 <b>طلب #{order.id}</b>\n"
        f"🏷 {name} × {order.quantity}\n"
        f"💰 {money(order.total)}\n"
        f"📌 {status}\n"
        f"📅 {created}\n\n"
        f"<blockquote><code>{body}</code></blockquote>"
    )


async def _user_orders_page(
    session: AsyncSession, user_id: int, page: int
) -> tuple[list[Order], int]:
    count = (
        await session.execute(
            select(func.count()).select_from(Order).where(Order.user_id == user_id)
        )
    ).scalar_one()
    total_pages = max(1, (count + PAGE_SIZE - 1) // PAGE_SIZE)
    page = max(0, min(page, total_pages - 1))
    result = await session.execute(
        select(Order)
        .where(Order.user_id == user_id)
        .options(selectinload(Order.product))
        .order_by(Order.id.desc())
        .offset(page * PAGE_SIZE)
        .limit(PAGE_SIZE)
    )
    return list(result.scalars().all()), total_pages


async def show_my_orders(
    target: Message | CallbackQuery, session: AsyncSession, page: int = 0
) -> None:
    user = target.from_user
    assert user is not None
    orders, total_pages = await _user_orders_page(session, user.id, page)
    text = render_order_list_html(orders, page, total_pages)
    kb = _orders_list_kb(orders, page, total_pages)
    if isinstance(target, CallbackQuery):
        await target.message.edit_text(text, reply_markup=kb, parse_mode="HTML")
        await target.answer()
    else:
        await target.answer(text, reply_markup=kb, parse_mode="HTML")


@router.message(Command("orders"))
@router.message(F.text.in_({"📋 طلباتي", "📋 My Orders"}))
async def cmd_orders(message: Message, session: AsyncSession) -> None:
    await show_my_orders(message, session, 0)


# Keep handler registered; referrals menu wired in referrals handler


@router.callback_query(F.data.startswith("myorders:page:"))
async def cb_orders_page(callback: CallbackQuery, session: AsyncSession) -> None:
    page = int(callback.data.split(":")[-1])
    await show_my_orders(callback, session, page)


@router.callback_query(F.data.startswith("myorders:view:"))
async def cb_order_view(callback: CallbackQuery, session: AsyncSession) -> None:
    parts = callback.data.split(":")
    order_id = int(parts[2])
    page = int(parts[3]) if len(parts) > 3 else 0
    order = await session.get(Order, order_id)
    if order is None or order.user_id != callback.from_user.id:
        from app.ui.stale import answer_stale

        await answer_stale(callback)
        return
    # Ensure product loaded
    if order.product_id and order.product is None:
        order.product = await session.get(Product, order.product_id)
    credentials: list[str] = []
    if order.status == OrderStatus.DELIVERED and order.delivery_payload:
        credentials = decrypt_lines(order.delivery_payload)
    text = render_order_detail_html(order, credentials)
    await callback.message.edit_text(
        text,
        reply_markup=_order_detail_kb(order, page, credentials),
        parse_mode="HTML",
    )
    await callback.answer()
