from __future__ import annotations

from aiogram.types import CopyTextButton, InlineKeyboardButton, InlineKeyboardMarkup

from app.services.pricing import money
from app.ui.icons import btn


def _trunc(text: str, n: int = 40) -> str:
    return text if len(text) <= n else text[: n - 1] + "…"


def shop_list_kb(products: list[tuple[int, str, float]]) -> InlineKeyboardMarkup:
    rows = [
        [
            InlineKeyboardButton(
                text=_trunc(f"{name} — {money(price)}"),
                callback_data=f"shop:view:{pid}",
            )
        ]
        for pid, name, price in products
    ]
    return InlineKeyboardMarkup(
        inline_keyboard=rows or [[InlineKeyboardButton(text="—", callback_data="noop")]]
    )


def product_card_kb(
    product_id: int, price: float, *, stock: int = 1
) -> InlineKeyboardMarkup:
    if stock <= 0:
        rows = [
            [btn("notify", "🔔 أعلمني عند التوفر", callback_data=f"shop:notify:{product_id}", style="primary")],
            [btn("back", "↩️ رجوع", callback_data="shop:list")],
        ]
    else:
        rows = [
            [
                btn(
                    "pay",
                    f"🛒 شراء — {money(price)}",
                    callback_data=f"shop:buy:{product_id}",
                    style="success",
                ),
                btn("back", "↩️ رجوع", callback_data="shop:list"),
            ]
        ]
    return InlineKeyboardMarkup(inline_keyboard=rows)


def confirm_kb(order_id: int, qty: int, total: float, stock: int) -> InlineKeyboardMarkup:
    stepper: list[InlineKeyboardButton] = []
    if qty > 1:
        stepper.append(
            InlineKeyboardButton(text="➖", callback_data=f"shop:qty:{order_id}:{qty - 1}")
        )
    stepper.append(InlineKeyboardButton(text=str(qty), callback_data="noop"))
    if qty < stock:
        stepper.append(
            InlineKeyboardButton(text="➕", callback_data=f"shop:qty:{order_id}:{qty + 1}")
        )

    return InlineKeyboardMarkup(
        inline_keyboard=[
            stepper,
            [
                btn(
                    "pay",
                    f"💳 ادفع {money(total)}",
                    callback_data=f"shop:paymethods:{order_id}",
                    style="success",
                )
            ],
            [
                InlineKeyboardButton(text="🎟️ كوبون", callback_data=f"shop:coupon:{order_id}"),
                btn("cancel", "❌ إلغاء", callback_data=f"shop:cancel:{order_id}", style="danger"),
            ],
            [
                btn(
                    "back",
                    "↩️ رجوع",
                    callback_data=f"shop:view_order:{order_id}",
                )
            ],
        ]
    )


def payment_methods_kb(
    order_id: int,
    enabled: dict[str, bool],
    support_username: str,
) -> InlineKeyboardMarkup:
    rows: list[list[InlineKeyboardButton]] = []
    if enabled.get("sham_cash"):
        rows.append(
            [
                btn(
                    "sham",
                    "💚 شام كاش (Sham Cash)",
                    callback_data=f"pay:sham:{order_id}",
                    style="primary",
                )
            ]
        )
    if enabled.get("binance"):
        rows.append(
            [
                btn(
                    "binance",
                    "💛 Binance Pay",
                    callback_data=f"pay:binance:{order_id}",
                    style="primary",
                )
            ]
        )
    if enabled.get("crypto"):
        rows.append(
            [
                btn(
                    "crypto",
                    "💎 Crypto (USDT)",
                    callback_data=f"pay:crypto:{order_id}",
                    style="primary",
                )
            ]
        )
    if enabled.get("support"):
        uname = support_username.lstrip("@") or "support"
        rows.append(
            [
                btn(
                    "support",
                    "💬 تواصل مع الدعم",
                    url=f"https://t.me/{uname}",
                    style="primary",
                )
            ]
        )
    rows.append(
        [
            btn(
                "back",
                "↩️ رجوع للمنتج",
                callback_data=f"shop:view_order:{order_id}",
            )
        ]
    )
    return InlineKeyboardMarkup(inline_keyboard=rows)


def sham_cash_kb(order_id: int, account: str) -> InlineKeyboardMarkup:
    rows: list[list[InlineKeyboardButton]] = []
    if account:
        rows.append(
            [
                InlineKeyboardButton(
                    text=_trunc(f"📋 {account} — نسخ"),
                    copy_text=CopyTextButton(text=account),
                )
            ]
        )
    rows.append(
        [
            btn(
                "ok",
                "✅ تم الدفع (رفع الإيصال)",
                callback_data=f"pay:sham_upload:{order_id}",
                style="success",
            )
        ]
    )
    rows.append(
        [
            btn("cancel", "❌ إلغاء", callback_data=f"shop:cancel:{order_id}", style="danger"),
            btn("back", "↩️ رجوع", callback_data=f"shop:paymethods:{order_id}"),
        ]
    )
    return InlineKeyboardMarkup(inline_keyboard=rows)


def binance_or_crypto_kb(order_id: int, copy_value: str, method: str) -> InlineKeyboardMarkup:
    rows: list[list[InlineKeyboardButton]] = []
    if copy_value:
        label = "Pay ID" if method == "binance" else "USDT"
        rows.append(
            [
                InlineKeyboardButton(
                    text=_trunc(f"🆔 {copy_value} — Copy"),
                    copy_text=CopyTextButton(text=copy_value),
                )
            ]
        )
    rows.append(
        [
            InlineKeyboardButton(
                text="ℹ️ أين رقم الطلب؟",
                callback_data=f"pay:help_txid:{order_id}",
            )
        ]
    )
    rows.append(
        [
            btn("cancel", "❌ إلغاء", callback_data=f"shop:cancel:{order_id}", style="danger"),
            btn("back", "↩️ رجوع", callback_data=f"shop:paymethods:{order_id}"),
        ]
    )
    return InlineKeyboardMarkup(inline_keyboard=rows)


def admin_review_kb(order_id: int) -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(
        inline_keyboard=[
            [
                btn(
                    "ok",
                    "✅ قبول وشراء فوري",
                    callback_data=f"admin:approve:{order_id}",
                    style="success",
                )
            ],
            [
                btn(
                    "cancel",
                    "❌ رفض",
                    callback_data=f"admin:reject:{order_id}",
                    style="danger",
                )
            ],
        ]
    )


def after_delivery_admin_kb(order_id: int) -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(
        inline_keyboard=[
            [
                InlineKeyboardButton(
                    text="📢 نشر في قناة الثقة",
                    callback_data=f"admin:trust_proof:{order_id}",
                )
            ]
        ]
    )


def retry_fulfill_kb(order_id: int) -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(
        inline_keyboard=[
            [
                btn(
                    "ok",
                    "✅ شراء الآن",
                    callback_data=f"admin:retry_fulfill:{order_id}",
                    style="success",
                )
            ],
            [
                InlineKeyboardButton(
                    text="🔄 إعادة محاولة",
                    callback_data=f"admin:retry_fulfill:{order_id}",
                )
            ],
            [
                btn(
                    "cancel",
                    "❌ رفض / إلغاء",
                    callback_data=f"admin:reject:{order_id}",
                    style="danger",
                )
            ],
        ]
    )
