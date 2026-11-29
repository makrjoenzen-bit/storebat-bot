from __future__ import annotations

import logging
from datetime import datetime, timedelta, timezone
from typing import Optional

from aiogram import Bot
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.config import get_settings
from app.i18n import t
from app.models import (
    Order,
    OrderStatus,
    ReferralCampaign,
    ReferralReward,
    SETTING_REFERRAL_BURST_PREFIX,
    User,
    UserEvent,
)
from app.services.settings_svc import get_setting, set_setting
from app.services.users import log_event, utcnow

logger = logging.getLogger(__name__)


class ReferralError(Exception):
    pass


async def attribute_referral(
    session: AsyncSession,
    *,
    invitee: User,
    referrer_id: int,
    bot: Bot | None = None,
) -> bool:
    """
    Attribute referral only for brand-new users (caller ensures created=True).
    Immutable referred_by; no self-referral; referrer must exist and not be banned.
    """
    if invitee.referred_by is not None:
        return False
    if referrer_id == invitee.telegram_id:
        raise ReferralError("self_referral")
    referrer = await session.get(User, referrer_id)
    if referrer is None or referrer.is_banned:
        return False
    if invitee.is_banned:
        return False
    invitee.referred_by = referrer_id
    await log_event(
        session,
        invitee.telegram_id,
        "referral_attributed",
        {"referrer": referrer_id},
    )
    await session.flush()
    await _maybe_burst_alert(session, referrer_id, bot)
    # channel_join qualification
    cfg = get_settings()
    if cfg.referral_qualify_mode == "channel_join" and invitee.channel_verified_at:
        await on_invitee_qualified(session, invitee, bot=bot)
    return True


async def _maybe_burst_alert(
    session: AsyncSession, referrer_id: int, bot: Bot | None
) -> None:
    cfg = get_settings()
    since = utcnow() - timedelta(hours=1)
    count = (
        await session.execute(
            select(func.count())
            .select_from(User)
            .where(User.referred_by == referrer_id, User.created_at >= since)
        )
    ).scalar_one()
    if count <= cfg.referral_burst_limit:
        return
    key = f"{SETTING_REFERRAL_BURST_PREFIX}{referrer_id}"
    if await get_setting(session, key, "0") == "1":
        return
    if bot:
        from app.telegram_safe import safe_send_message

        for admin_id in cfg.admin_ids:
            await safe_send_message(
                bot,
                admin_id,
                f"⚠️ Referral burst: user <code>{referrer_id}</code> "
                f"got {count} invitees in 1h",
                parse_mode="HTML",
            )
    await set_setting(session, key, "1")


async def count_invites(session: AsyncSession, referrer_id: int) -> dict[str, int]:
    rows = list(
        (
            await session.execute(select(User).where(User.referred_by == referrer_id))
        ).scalars().all()
    )
    total = len(rows)
    qualified = 0
    for u in rows:
        if await is_qualified(session, u):
            qualified += 1
    return {"total": total, "qualified": qualified, "pending": total - qualified}


async def is_qualified(session: AsyncSession, invitee: User) -> bool:
    if invitee.is_banned:
        return False
    cfg = get_settings()
    if cfg.referral_qualify_mode == "channel_join":
        return invitee.channel_verified_at is not None
    # first_purchase: DELIVERED with total >= REFERRAL_MIN_ORDER_USD
    from app.money import D

    min_usd = D(cfg.referral_min_order_usd)
    result = await session.execute(
        select(Order).where(
            Order.user_id == invitee.telegram_id,
            Order.status == OrderStatus.DELIVERED,
        )
    )
    for o in result.scalars().all():
        if D(o.total) >= min_usd:
            return True
    return False


async def on_invitee_qualified(
    session: AsyncSession, invitee: User, bot: Bot | None = None
) -> None:
    if invitee.referred_by is None:
        return
    if not await is_qualified(session, invitee):
        return
    referrer = await session.get(User, invitee.referred_by)
    if referrer is None or referrer.is_banned:
        return
    stats = await count_invites(session, referrer.telegram_id)
    # Notify referrer once per invitee qualify — use event log
    already = (
        await session.execute(
            select(func.count())
            .select_from(UserEvent)
            .where(
                UserEvent.user_id == referrer.telegram_id,
                UserEvent.event == "referral_qualify_notify",
                UserEvent.meta.contains(str(invitee.telegram_id)),
            )
        )
    ).scalar_one()
    if already == 0 and bot:
        lang = referrer.language or "ar"
        campaigns = await active_campaigns(session)
        progress = "—"
        if campaigns:
            c = campaigns[0]
            progress = f"{stats['qualified']}/{c.threshold}"
        from app.telegram_safe import safe_send_message

        await safe_send_message(
            bot,
            referrer.telegram_id,
            t(lang, "referral_qualified_notify", progress=progress),
            parse_mode=None,
        )
        await log_event(
            session,
            referrer.telegram_id,
            "referral_qualify_notify",
            {"invitee": invitee.telegram_id},
        )
    await maybe_open_reward(session, referrer, stats["qualified"], bot=bot)


async def active_campaigns(session: AsyncSession) -> list[ReferralCampaign]:
    result = await session.execute(
        select(ReferralCampaign).where(ReferralCampaign.active.is_(True)).order_by(ReferralCampaign.id)
    )
    return list(result.scalars().all())


async def maybe_open_reward(
    session: AsyncSession,
    referrer: User,
    qualified: int,
    bot: Bot | None = None,
) -> list[ReferralReward]:
    """Create pending reward rows when thresholds crossed; never auto-deliver."""
    opened: list[ReferralReward] = []
    for camp in await active_campaigns(session):
        if camp.threshold <= 0:
            continue
        times = qualified // camp.threshold
        times = min(times, camp.max_times_per_user)
        for occ in range(1, times + 1):
            existing = (
                await session.execute(
                    select(ReferralReward).where(
                        ReferralReward.campaign_id == camp.id,
                        ReferralReward.user_id == referrer.telegram_id,
                        ReferralReward.occurrence == occ,
                    )
                )
            ).scalar_one_or_none()
            if existing:
                continue
            reward = ReferralReward(
                campaign_id=camp.id,
                user_id=referrer.telegram_id,
                occurrence=occ,
                status="pending",
            )
            session.add(reward)
            await session.flush()
            opened.append(reward)
            if bot:
                await _notify_admin_reward(session, bot, referrer, camp, reward, qualified)
    return opened


async def _notify_admin_reward(
    session: AsyncSession,
    bot: Bot,
    referrer: User,
    camp: ReferralCampaign,
    reward: ReferralReward,
    qualified: int,
) -> None:
    from aiogram.types import InlineKeyboardButton, InlineKeyboardMarkup

    from app.services.users import customer_block_html

    invitees = list(
        (
            await session.execute(
                select(User).where(User.referred_by == referrer.telegram_id)
            )
        ).scalars().all()
    )
    qualified_list = []
    for u in invitees:
        if await is_qualified(session, u):
            qualified_list.append(f"• {u.telegram_id} @{u.username or '—'}")
    text = (
        f"🎁 <b>مكافأة دعوة مستحقة</b>\n"
        f"الحملة: {camp.name} (#{camp.id})\n"
        f"العتبة: {camp.threshold} · الحدوث: {reward.occurrence}\n"
        f"مؤهلون: {qualified}\n"
        f"{customer_block_html(referrer)}\n\n"
        f"المدعوون المؤهلون:\n" + ("\n".join(qualified_list[:20]) or "—")
    )
    kb = InlineKeyboardMarkup(
        inline_keyboard=[
            [
                InlineKeyboardButton(
                    text="✅ منح المكافأة",
                    callback_data=f"admin:ref_grant:{reward.id}",
                )
            ],
            [
                InlineKeyboardButton(
                    text="❌ رفض",
                    callback_data=f"admin:ref_reject:{reward.id}",
                )
            ],
        ]
    )
    cfg = get_settings()
    from app.telegram_safe import safe_send_message

    for admin_id in cfg.admin_ids:
        await safe_send_message(bot, admin_id, text, reply_markup=kb, parse_mode="HTML")


async def grant_reward(
    session: AsyncSession,
    reward: ReferralReward,
    *,
    credentials: list[str] | None = None,
    bot: Bot | None = None,
) -> bool:
    """Idempotent grant. Returns False if already granted/rejected."""
    if reward.status == "granted":
        return False
    if reward.status == "rejected":
        return False
    from app.services.crypto_box import encrypt_text

    if credentials:
        reward.delivery_payload = encrypt_text("\n".join(credentials))
    reward.status = "granted"
    reward.granted_at = utcnow()
    await log_event(
        session, reward.user_id, "reward_granted", {"reward_id": reward.id}
    )
    await session.flush()
    if bot:
        from app.security.html_safe import h
        from app.telegram_safe import safe_send_message

        user = await session.get(User, reward.user_id)
        lang = (user.language if user else None) or "ar"
        msg = t(lang, "referral_reward_granted")
        if credentials:
            from app.services.delivery_format import delivery_copy_kb

            body = h("\n".join(credentials))
            msg += f"\n\n<blockquote><code>{body}</code></blockquote>"
            await safe_send_message(
                bot,
                reward.user_id,
                msg,
                parse_mode="HTML",
                reply_markup=delivery_copy_kb(credentials),
            )
        else:
            await safe_send_message(bot, reward.user_id, msg, parse_mode="HTML")
    return True


def referral_link(bot_username: str, telegram_id: int) -> str:
    return f"https://t.me/{bot_username.lstrip('@')}?start=ref_{telegram_id}"
