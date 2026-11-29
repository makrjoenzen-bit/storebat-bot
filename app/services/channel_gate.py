from __future__ import annotations

import logging
import time
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from typing import Any, Optional

from aiogram import Bot
from aiogram.types import InlineKeyboardButton, InlineKeyboardMarkup
from sqlalchemy.ext.asyncio import AsyncSession

from app.config import get_settings
from app.i18n import t
from app.models import SETTING_GATE_API_OUTAGE_ALERTED, SETTING_GATE_BOT_NOT_ADMIN_ALERTED, User
from app.services.settings_svc import get_setting, set_setting
from app.services.users import log_event, utcnow

logger = logging.getLogger(__name__)

# In-memory membership cache: user_id -> (ok, monotonic_ts)
_cache: dict[int, tuple[bool, float]] = {}
_MEMBER_OK = {"creator", "administrator", "member"}


@dataclass
class GateCheckResult:
    ok: bool
    reason: str = ""
    used_grace: bool = False
    api_error: bool = False


def clear_gate_cache(user_id: int | None = None) -> None:
    if user_id is None:
        _cache.clear()
    else:
        _cache.pop(user_id, None)


def is_member_status(status: str, *, is_member_flag: bool | None = None) -> bool:
    status = (status or "").lower()
    if status in _MEMBER_OK:
        return True
    if status == "restricted" and is_member_flag is True:
        return True
    return False


def gate_keyboard(lang: str = "ar") -> InlineKeyboardMarkup:
    cfg = get_settings()
    url = (cfg.required_channel_url or "").strip() or "https://t.me/"
    join = t(lang, "gate_join_btn")
    check = t(lang, "gate_check_btn")
    return InlineKeyboardMarkup(
        inline_keyboard=[
            [InlineKeyboardButton(text=join, url=url)],
            [InlineKeyboardButton(text=check, callback_data="gate:check")],
        ]
    )


def language_keyboard() -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(
        inline_keyboard=[
            [
                InlineKeyboardButton(text="🇸🇦 العربية", callback_data="lang:set:ar"),
                InlineKeyboardButton(text="🇬🇧 English", callback_data="lang:set:en"),
            ]
        ]
    )


def gate_message_html(lang: str = "ar") -> str:
    return t(lang, "gate_required")


async def check_membership(
    bot: Bot,
    session: AsyncSession,
    user: User,
    *,
    force: bool = False,
) -> GateCheckResult:
    """
    Check channel membership with cache + 24h grace on API errors.
    Admins bypass via middleware (not here).
    """
    cfg = get_settings()
    if not cfg.gate_enabled:
        return GateCheckResult(ok=True, reason="gate_disabled")

    now_m = time.monotonic()
    if not force and user.telegram_id in _cache:
        ok, ts = _cache[user.telegram_id]
        if now_m - ts < cfg.gate_cache_seconds:
            return GateCheckResult(ok=ok, reason="cache")

    try:
        member = await bot.get_chat_member(cfg.required_channel_id, user.telegram_id)
        status = getattr(member, "status", "")
        # aiogram ChatMemberRestricted has is_member
        is_member_flag = getattr(member, "is_member", None)
        ok = is_member_status(str(status), is_member_flag=is_member_flag)
        _cache[user.telegram_id] = (ok, now_m)
        if ok:
            was_new = user.channel_verified_at is None
            if was_new:
                user.channel_verified_at = utcnow()
                await log_event(session, user.telegram_id, "gate_pass")
                await session.flush()
                if user.referred_by is not None:
                    try:
                        from app.services.referrals import on_invitee_qualified

                        await on_invitee_qualified(session, user, bot=bot)
                    except Exception:
                        logger.exception("referral channel_join qualify failed")
            # clear outage flag on success path
            await set_setting(session, SETTING_GATE_API_OUTAGE_ALERTED, "0")
        return GateCheckResult(ok=ok, reason=str(status))
    except Exception as exc:
        logger.warning("getChatMember failed for %s: %s", user.telegram_id, exc)
        # Grace: verified within 24h
        if user.channel_verified_at:
            age = utcnow() - user.channel_verified_at
            if age <= timedelta(hours=24):
                _cache[user.telegram_id] = (True, now_m)
                return GateCheckResult(ok=True, reason="grace_24h", used_grace=True, api_error=True)
        _cache[user.telegram_id] = (False, now_m)
        return GateCheckResult(ok=False, reason=str(exc)[:120], api_error=True)


async def alert_gate_api_outage_once(
    bot: Bot, session: AsyncSession, detail: str
) -> None:
    already = await get_setting(session, SETTING_GATE_API_OUTAGE_ALERTED, "0")
    if already == "1":
        return
    cfg = get_settings()
    for admin_id in cfg.admin_ids:
        try:
            await bot.send_message(
                admin_id,
                f"⚠️ فشل التحقق من اشتراك القناة (API).\n<code>{detail}</code>",
                parse_mode="HTML",
            )
        except Exception:
            pass
    await set_setting(session, SETTING_GATE_API_OUTAGE_ALERTED, "1")


async def ensure_bot_is_channel_admin(bot: Bot, session: AsyncSession) -> bool:
    cfg = get_settings()
    if not cfg.gate_enabled:
        return True
    try:
        me = await bot.get_me()
        member = await bot.get_chat_member(cfg.required_channel_id, me.id)
        status = getattr(member, "status", "")
        ok = status in {"administrator", "creator"}
        if not ok:
            already = await get_setting(session, SETTING_GATE_BOT_NOT_ADMIN_ALERTED, "0")
            if already != "1":
                for admin_id in cfg.admin_ids:
                    try:
                        await bot.send_message(
                            admin_id,
                            "🚨 البوت ليس مشرفاً في REQUIRED_CHANNEL — بوابة الاشتراك لن تعمل.",
                        )
                    except Exception:
                        pass
                await set_setting(session, SETTING_GATE_BOT_NOT_ADMIN_ALERTED, "1")
        else:
            await set_setting(session, SETTING_GATE_BOT_NOT_ADMIN_ALERTED, "0")
        return ok
    except Exception as exc:
        logger.exception("channel admin check failed")
        already = await get_setting(session, SETTING_GATE_BOT_NOT_ADMIN_ALERTED, "0")
        if already != "1":
            for admin_id in cfg.admin_ids:
                try:
                    await bot.send_message(
                        admin_id,
                        f"🚨 تعذر التحقق من صلاحية البوت في القناة: <code>{exc}</code>",
                        parse_mode="HTML",
                    )
                except Exception:
                    pass
            await set_setting(session, SETTING_GATE_BOT_NOT_ADMIN_ALERTED, "1")
        return False
