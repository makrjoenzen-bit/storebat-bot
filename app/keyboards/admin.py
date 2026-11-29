from __future__ import annotations

from aiogram.types import InlineKeyboardButton, InlineKeyboardMarkup

from app.services.pricing import money


def admin_menu_kb() -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(
        inline_keyboard=[
            [
                InlineKeyboardButton(
                    text="🔄 مزامنة منتجات StoreBat",
                    callback_data="admin:sync",
                )
            ],
            [
                InlineKeyboardButton(
                    text="💰 رصيد StoreBat",
                    callback_data="admin:storebat_balance",
                )
            ],
            [
                InlineKeyboardButton(
                    text="📦 منتجات StoreBat",
                    callback_data="admin:products:storebat",
                )
            ],
            [
                InlineKeyboardButton(
                    text="➕ إضافة منتج خاص",
                    callback_data="admin:custom:new",
                )
            ],
            [
                InlineKeyboardButton(
                    text="🛍 منتجاتي الخاصة",
                    callback_data="admin:products:custom",
                )
            ],
            [
                InlineKeyboardButton(
                    text="⚙️ إعدادات الدفع والقناة",
                    callback_data="admin:settings",
                )
            ],
            [
                InlineKeyboardButton(text="🎟️ الكوبونات", callback_data="admin:coupons"),
                InlineKeyboardButton(
                    text="📦 الطلبات المعلقة",
                    callback_data="admin:pending",
                ),
            ],
            [
                InlineKeyboardButton(text="📊 إحصائيات", callback_data="admin:stats"),
                InlineKeyboardButton(text="📣 بث", callback_data="admin:broadcast"),
            ],
            [
                InlineKeyboardButton(text="🔎 بحث طلب", callback_data="admin:search"),
                InlineKeyboardButton(text="🧪 فحص النظام", callback_data="admin:selfcheck"),
            ],
            [
                InlineKeyboardButton(text="🚫 حظر مستخدم", callback_data="admin:ban"),
                InlineKeyboardButton(text="✅ فك حظر", callback_data="admin:unban"),
            ],
            [
                InlineKeyboardButton(text="👥 العملاء", callback_data="admin:customers"),
                InlineKeyboardButton(text="🎁 حملات الدعوات", callback_data="admin:ref_campaigns"),
            ],
            [
                InlineKeyboardButton(
                    text="🔄 إعادة محاولة كل العالق",
                    callback_data="admin:retry_all_stuck",
                )
            ],
        ]
    )


def product_admin_kb(product_id: int, visible: bool) -> InlineKeyboardMarkup:
    vis = "👁 إخفاء" if visible else "👁 إظهار"
    return InlineKeyboardMarkup(
        inline_keyboard=[
            [
                InlineKeyboardButton(
                    text="💰 تعديل السعر",
                    callback_data=f"admin:edit_price:{product_id}",
                ),
                InlineKeyboardButton(
                    text="🛡️ الضمان",
                    callback_data=f"admin:edit_warranty:{product_id}",
                ),
            ],
            [
                InlineKeyboardButton(
                    text="📋 الوصف",
                    callback_data=f"admin:edit_desc:{product_id}",
                ),
                InlineKeyboardButton(
                    text=vis,
                    callback_data=f"admin:toggle_vis:{product_id}",
                ),
            ],
            [
                InlineKeyboardButton(
                    text="📢 إعلان توفر",
                    callback_data=f"admin:publish_restock:{product_id}",
                ),
                InlineKeyboardButton(
                    text="🚫 إعلان نفاد",
                    callback_data=f"admin:publish_soldout:{product_id}",
                ),
            ],
            [
                InlineKeyboardButton(
                    text="📥 إضافة مخزون",
                    callback_data=f"admin:add_stock:{product_id}",
                )
            ],
            [
                InlineKeyboardButton(
                    text="🗂 تصنيف",
                    callback_data=f"admin:edit_category:{product_id}",
                ),
                InlineKeyboardButton(
                    text="📉 حد المخزون",
                    callback_data=f"admin:edit_lowstock:{product_id}",
                ),
            ],
            [InlineKeyboardButton(text="↩️ رجوع", callback_data="admin:menu")],
        ]
    )


def products_list_kb(
    products: list[tuple[int, str, float]],
    source: str,
) -> InlineKeyboardMarkup:
    rows = [
        [
            InlineKeyboardButton(
                text=f"{name} — {money(price)}",
                callback_data=f"admin:product:{pid}",
            )
        ]
        for pid, name, price in products
    ]
    rows.append([InlineKeyboardButton(text="↩️ رجوع", callback_data="admin:menu")])
    return InlineKeyboardMarkup(inline_keyboard=rows)


def settings_kb(flags: dict[str, bool]) -> InlineKeyboardMarkup:
    def flag(key: str, label: str) -> str:
        return f"{'✅' if flags.get(key) else '❌'} {label}"

    return InlineKeyboardMarkup(
        inline_keyboard=[
            [
                InlineKeyboardButton(
                    text="🔢 رقم شام كاش",
                    callback_data="admin:set:sham_account",
                )
            ],
            [
                InlineKeyboardButton(
                    text="🖼 رفع QR شام كاش",
                    callback_data="admin:set:sham_qr",
                )
            ],
            [
                InlineKeyboardButton(
                    text="💱 سعر الصرف SYP",
                    callback_data="admin:set:syp_rate",
                )
            ],
            [
                InlineKeyboardButton(
                    text="💛 Binance Pay ID",
                    callback_data="admin:set:binance",
                )
            ],
            [
                InlineKeyboardButton(
                    text="💎 USDT Address",
                    callback_data="admin:set:usdt",
                )
            ],
            [
                InlineKeyboardButton(
                    text="📢 Trust Channel ID",
                    callback_data="admin:set:trust",
                )
            ],
            [
                InlineKeyboardButton(
                    text="💬 Support Username",
                    callback_data="admin:set:support",
                )
            ],
            [
                InlineKeyboardButton(
                    text=flag("sham_cash", "Sham Cash"),
                    callback_data="admin:toggle_pay:sham_cash",
                ),
                InlineKeyboardButton(
                    text=flag("binance", "Binance"),
                    callback_data="admin:toggle_pay:binance",
                ),
            ],
            [
                InlineKeyboardButton(
                    text=flag("crypto", "Crypto"),
                    callback_data="admin:toggle_pay:crypto",
                ),
                InlineKeyboardButton(
                    text=flag("support", "Support"),
                    callback_data="admin:toggle_pay:support",
                ),
            ],
            [InlineKeyboardButton(text="↩️ رجوع", callback_data="admin:menu")],
        ]
    )


def delivery_type_kb() -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(
        inline_keyboard=[
            [
                InlineKeyboardButton(
                    text="مخزون جاهز",
                    callback_data="admin:dtype:stock",
                )
            ],
            [
                InlineKeyboardButton(
                    text="تسليم يدوي",
                    callback_data="admin:dtype:manual",
                )
            ],
            [InlineKeyboardButton(text="❌ إلغاء", callback_data="admin:menu")],
        ]
    )


def supplier_skip_kb() -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(
        inline_keyboard=[
            [InlineKeyboardButton(text="⏭ تخطي", callback_data="admin:supplier_skip")],
            [InlineKeyboardButton(text="❌ إلغاء", callback_data="admin:menu")],
        ]
    )


def coupons_kb(coupons: list[tuple[int, str, bool]]) -> InlineKeyboardMarkup:
    rows = [
        [
            InlineKeyboardButton(
                text=f"{'✅' if active else '❌'} {code}",
                callback_data=f"admin:coupon_toggle:{cid}",
            )
        ]
        for cid, code, active in coupons
    ]
    rows.insert(
        0,
        [InlineKeyboardButton(text="➕ كوبون جديد", callback_data="admin:coupon_new")],
    )
    rows.append([InlineKeyboardButton(text="↩️ رجوع", callback_data="admin:menu")])
    return InlineKeyboardMarkup(inline_keyboard=rows)


def pending_orders_kb(orders: list[tuple[int, str, float]]) -> InlineKeyboardMarkup:
    rows = [
        [
            InlineKeyboardButton(
                text=f"#{oid} {label} — {money(total)}",
                callback_data=f"admin:order:{oid}",
            )
        ]
        for oid, label, total in orders
    ]
    rows.append([InlineKeyboardButton(text="↩️ رجوع", callback_data="admin:menu")])
    return InlineKeyboardMarkup(inline_keyboard=rows or rows)
