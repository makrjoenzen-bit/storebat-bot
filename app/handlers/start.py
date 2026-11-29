from __future__ import annotations

from aiogram import Bot, F, Router
from aiogram.filters import Command, CommandObject, CommandStart
from aiogram.types import CallbackQuery, InlineKeyboardButton, InlineKeyboardMarkup, Message
from sqlalchemy.ext.asyncio import AsyncSession

from app.config import get_settings
from app.i18n import t
from app.keyboards.main import main_menu_kb
from app.models import SETTING_SUPPORT_USERNAME, User
from app.services.channel_gate import (
    check_membership,
    clear_gate_cache,
    gate_keyboard,
    gate_message_html,
    language_keyboard,
)
from app.services.settings_svc import get_setting
from app.services.users import log_event, upsert_user

router = Router(name="start")


async def _user_lang(session: AsyncSession, user_id: int) -> str:
    user = await session.get(User, user_id)
    if user and user.language:
        return user.language
    return get_settings().lang or "ar"


async def ensure_profile(
    session: AsyncSession,
    user_id: int,
    username: str | None,
    first_name: str | None = None,
    last_name: str | None = None,
) -> User:
    user, _ = await upsert_user(
        session,
        telegram_id=user_id,
        username=username,
        first_name=first_name,
        last_name=last_name,
    )
    return user


async def resume_pending_payload(
    message: Message,
    session: AsyncSession,
    user: User,
    bot: Bot,
) -> bool:
    """Resume deep-link after gate. Returns True if something was handled."""
    payload = (user.pending_start_payload or "").strip()
    if not payload:
        return False
    user.pending_start_payload = None
    await session.flush()

    if payload.startswith("buy_"):
        from app.handlers.shop import show_product_card

        try:
            product_id = int(payload.split("_", 1)[1])
        except ValueError:
            return False
        await show_product_card(message, session, product_id)
        return True
    if payload.startswith("notify_"):
        from app.services.notify_stock import subscribe_product

        try:
            product_id = int(payload.split("_", 1)[1])
        except ValueError:
            return False
        lang = user.language or "ar"
        created = await subscribe_product(session, user.telegram_id, product_id)
        key = "notify_subscribed" if created else "notify_already"
        await message.answer(t(lang, key))
        return True
    if payload.startswith("ref_"):
        # Attribution already handled at first /start; nothing else to resume
        return False
    return False


async def show_post_gate_menu(
    message: Message, session: AsyncSession, user: User, bot: Bot
) -> None:
    lang = user.language or "ar"
    cfg = get_settings()
    await message.answer(
        t(lang, "welcome", bot=cfg.bot_username),
        reply_markup=main_menu_kb(lang),
        parse_mode="HTML",
    )
    await resume_pending_payload(message, session, user, bot)


@router.message(CommandStart())
async def cmd_start(
    message: Message,
    command: CommandObject,
    session: AsyncSession,
    bot: Bot,
) -> None:
    user, created = await upsert_user(
        session,
        telegram_id=message.from_user.id,
        username=message.from_user.username,
        first_name=message.from_user.first_name,
        last_name=message.from_user.last_name,
    )
    await log_event(session, user.telegram_id, "start", {"args": command.args or ""})

    args = (command.args or "").strip()
    if args:
        user.pending_start_payload = args[:255]
        # Referral attribution only for brand-new users
        if args.startswith("ref_") and created:
            from app.services.referrals import attribute_referral

            try:
                ref_id = int(args.split("_", 1)[1])
            except ValueError:
                ref_id = None
            if ref_id is not None:
                await attribute_referral(session, invitee=user, referrer_id=ref_id, bot=bot)
        await session.flush()

    cfg = get_settings()

    # 1) Language
    if user.language is None:
        await message.answer(t("ar", "choose_lang"), reply_markup=language_keyboard())
        return

    # 2) Channel gate
    if cfg.gate_enabled and not cfg.is_admin(user.telegram_id):
        result = await check_membership(bot, session, user, force=True)
        if not result.ok:
            await message.answer(
                gate_message_html(user.language),
                reply_markup=gate_keyboard(user.language),
                parse_mode="HTML",
            )
            return

    # 3) Menu (+ resume deep link)
    # Clear pending buy_/notify_ handled in show_post_gate_menu
    # If payload is buy_ and already verified, resume immediately
    if user.pending_start_payload and user.pending_start_payload.startswith(
        ("buy_", "notify_")
    ):
        await show_post_gate_menu(message, session, user, bot)
        return

    await show_post_gate_menu(message, session, user, bot)


@router.callback_query(F.data.startswith("lang:set:"))
async def cb_set_lang(
    callback: CallbackQuery, session: AsyncSession, bot: Bot
) -> None:
    lang = callback.data.split(":")[-1]
    if lang not in {"ar", "en"}:
        await callback.answer()
        return
    user, _ = await upsert_user(
        session,
        telegram_id=callback.from_user.id,
        username=callback.from_user.username,
        first_name=callback.from_user.first_name,
        last_name=callback.from_user.last_name,
    )
    user.language = lang
    await session.flush()
    await callback.answer(t(lang, "lang_switched"))

    cfg = get_settings()
    if cfg.gate_enabled and not cfg.is_admin(user.telegram_id):
        result = await check_membership(bot, session, user, force=True)
        if not result.ok:
            await callback.message.answer(
                gate_message_html(lang),
                reply_markup=gate_keyboard(lang),
                parse_mode="HTML",
            )
            return

    await callback.message.answer(
        t(lang, "welcome", bot=cfg.bot_username),
        reply_markup=main_menu_kb(lang),
        parse_mode="HTML",
    )
    # Fake Message-like resume via answering on callback message
    class _Msg:
        async def answer(self, *a, **k):
            return await callback.message.answer(*a, **k)

        from_user = callback.from_user

    await resume_pending_payload(_Msg(), session, user, bot)  # type: ignore[arg-type]


@router.callback_query(F.data == "gate:check")
async def cb_gate_check(
    callback: CallbackQuery, session: AsyncSession, bot: Bot
) -> None:
    user, _ = await upsert_user(
        session,
        telegram_id=callback.from_user.id,
        username=callback.from_user.username,
        first_name=callback.from_user.first_name,
        last_name=callback.from_user.last_name,
    )
    lang = user.language or "ar"
    clear_gate_cache(user.telegram_id)
    result = await check_membership(bot, session, user, force=True)
    if not result.ok:
        await callback.answer(t(lang, "gate_not_found"), show_alert=True)
        return
    await callback.answer(t(lang, "gate_ok"))
    cfg = get_settings()
    await callback.message.answer(
        t(lang, "welcome", bot=cfg.bot_username),
        reply_markup=main_menu_kb(lang),
        parse_mode="HTML",
    )

    class _Msg:
        async def answer(self, *a, **k):
            return await callback.message.answer(*a, **k)

        from_user = callback.from_user

    await resume_pending_payload(_Msg(), session, user, bot)  # type: ignore[arg-type]


@router.message(Command("shop"))
@router.message(F.text.in_({"🛍 المتجر", "🛍 Shop", "🛒 المتجر", "🛒 Shop"}))
async def cmd_shop(message: Message, session: AsyncSession) -> None:
    from app.handlers.shop import show_shop_list

    await show_shop_list(message, session)


@router.message(Command("help"))
@router.message(F.text.in_({"❓ مساعدة", "❓ Help"}))
async def cmd_help(message: Message, session: AsyncSession) -> None:
    lang = await _user_lang(session, message.from_user.id)
    await message.answer(t(lang, "help"), parse_mode="HTML")


@router.message(Command("support"))
@router.message(F.text.in_({"💬 الدعم", "💬 دعم", "💬 Support"}))
async def cmd_support(message: Message, session: AsyncSession) -> None:
    lang = await _user_lang(session, message.from_user.id)
    username = await get_setting(
        session, SETTING_SUPPORT_USERNAME, get_settings().support_username
    )
    username = (username or "support").lstrip("@")
    kb = InlineKeyboardMarkup(
        inline_keyboard=[
            [InlineKeyboardButton(text=f"💬 @{username}", url=f"https://t.me/{username}")]
        ]
    )
    await message.answer(t(lang, "support", username=username), reply_markup=kb)


@router.message(Command("lang"))
@router.message(F.text.in_({"🌐 اللغة", "🌐 Language"}))
async def cmd_lang(message: Message, session: AsyncSession) -> None:
    await message.answer(t("ar", "choose_lang"), reply_markup=language_keyboard())
