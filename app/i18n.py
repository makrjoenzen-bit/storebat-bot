from __future__ import annotations

from typing import Any

_STRINGS: dict[str, dict[str, str]] = {
    "ar": {
        "welcome": "👋 أهلاً بك في <b>{bot}</b>!\nاختر من القائمة أدناه.",
        "choose_lang": "🌐 اختر لغتك / Choose your language:",
        "help": (
            "❓ <b>المساعدة</b>\n\n"
            "• 🛍 المتجر — تصفح المنتجات\n"
            "• 📋 طلباتي — طلباتك\n"
            "• 🎁 الدعوات — رابط الدعوة\n"
            "• ادفع المبلغ بالضبط كما يظهر"
        ),
        "support": "💬 للدعم تواصل مع @{username}",
        "lang_switched": "✅ تم تغيير اللغة إلى العربية",
        "rate_limited": "⏳ يرجى التريّث قليلاً ثم المحاولة مجدداً.",
        "max_unpaid": "⚠️ لديك طلبات غير مدفوعة كثيرة. أكمل أو ألغِ أحدها أولاً.",
        "shop_empty": "🛒 المتجر فارغ حالياً.",
        "shop_title": "🛒 <b>المتجر</b>\nاختر قسماً أو ابحث بالاسم:",
        "search_prompt": "🔎 أرسل اسم المنتج للبحث:",
        "order_preparing": "⏳ طلبك قيد التحضير. سنُعلمك فور اكتمال التسليم.",
        "generic_error": "حدث خطأ غير متوقع. رقم المرجع: <code>{err_id}</code>",
        "dup_ref": "❌ هذا المرجع مستخدم مسبقاً (طلب #{oid}).",
        "dup_receipt": "❌ هذا الإيصال مستخدم مسبقاً (طلب #{oid}). أرسل إيصالاً جديداً.",
        "expired_late": "تم استلام الدفع لطلب منتهٍ — قيد مراجعة الأدمن.",
        "gate_required": "📢 الاشتراك بالقناة مطلوب للمتابعة.\nاشترك ثم اضغط ✅ تم الاشتراك.",
        "gate_join_btn": "📢 انضم للقناة",
        "gate_check_btn": "✅ تم الاشتراك",
        "gate_not_found": "لم يتم العثور على اشتراكك. تأكد من الاشتراك ثم أعد المحاولة.",
        "gate_ok": "✅ تم التحقق من الاشتراك. أهلاً بك!",
        "menu_shop": "🛍 المتجر",
        "menu_orders": "📋 طلباتي",
        "menu_referrals": "🎁 الدعوات",
        "menu_lang": "🌐 اللغة",
        "menu_support": "💬 الدعم",
        "sold_out": "❌ نفد المخزون",
        "notify_me": "🔔 أعلمني عند التوفر",
        "notify_subscribed": "✅ سنُعلمك عند توفر المنتج.",
        "notify_already": "🔔 أنت مشترك مسبقاً في تنبيه هذا المنتج.",
        "notify_ready": "🎉 المنتج <b>{name}</b> متوفر الآن!",
        "buy_now": "🛒 اشترِ الآن",
        "referrals_title": "🎁 <b>الدعوات</b>",
        "referral_link": "رابط دعوتك:",
        "referral_stats": "المدعوون: {total} · المؤهلون: {qualified} · قيد الانتظار: {pending}",
        "referral_progress": "التقدّم نحو المكافأة: {progress}",
        "referral_qualified_notify": "🎉 أحد المدعوين تأهّل! تقدّمك: {progress}",
        "referral_reward_granted": "🎁 تم منحك مكافأة الدعوة!",
    },
    "en": {
        "welcome": "👋 Welcome to <b>{bot}</b>!\nUse the menu below.",
        "choose_lang": "🌐 Choose your language / اختر لغتك:",
        "help": (
            "❓ <b>Help</b>\n\n"
            "• 🛍 Shop — browse\n"
            "• 📋 Orders — your orders\n"
            "• 🎁 Referrals — invite link\n"
            "• Pay the exact amount shown"
        ),
        "support": "💬 Contact support: @{username}",
        "lang_switched": "✅ Language set to English",
        "rate_limited": "⏳ Please slow down and try again.",
        "max_unpaid": "⚠️ Too many unpaid orders. Finish or cancel one first.",
        "shop_empty": "🛒 Shop is empty.",
        "shop_title": "🛒 <b>Shop</b>\nPick a category or search:",
        "search_prompt": "🔎 Send a product name to search:",
        "order_preparing": "⏳ Your order is being prepared. We'll notify you when ready.",
        "generic_error": "Unexpected error. Ref: <code>{err_id}</code>",
        "dup_ref": "❌ This payment ref was already used (order #{oid}).",
        "dup_receipt": "❌ This receipt was already used (order #{oid}).",
        "expired_late": "Payment received for an expired order — pending admin review.",
        "gate_required": "📢 Channel subscription is required.\nJoin then tap ✅ I have joined.",
        "gate_join_btn": "📢 Join channel",
        "gate_check_btn": "✅ I have joined",
        "gate_not_found": "Subscription not found. Join the channel and try again.",
        "gate_ok": "✅ Membership verified. Welcome!",
        "menu_shop": "🛍 Shop",
        "menu_orders": "📋 My Orders",
        "menu_referrals": "🎁 Referrals",
        "menu_lang": "🌐 Language",
        "menu_support": "💬 Support",
        "sold_out": "❌ Sold out",
        "notify_me": "🔔 Notify me when available",
        "notify_subscribed": "✅ We'll notify you when it's back.",
        "notify_already": "🔔 You're already subscribed for this product.",
        "notify_ready": "🎉 <b>{name}</b> is available again!",
        "buy_now": "🛒 Buy now",
        "referrals_title": "🎁 <b>Referrals</b>",
        "referral_link": "Your invite link:",
        "referral_stats": "Invited: {total} · Qualified: {qualified} · Pending: {pending}",
        "referral_progress": "Progress to reward: {progress}",
        "referral_qualified_notify": "🎉 An invite qualified! Progress: {progress}",
        "referral_reward_granted": "🎁 Your referral reward was granted!",
    },
}


def t(lang: str, key: str, **kwargs: Any) -> str:
    lang = (lang or "ar").lower()
    if lang not in _STRINGS:
        lang = "ar"
    template = _STRINGS[lang].get(key) or _STRINGS["ar"].get(key) or key
    try:
        return template.format(**kwargs)
    except Exception:
        return template
