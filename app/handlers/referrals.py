from __future__ import annotations

from aiogram import F, Router
from aiogram.filters import Command
from aiogram.types import CopyTextButton, InlineKeyboardButton, InlineKeyboardMarkup, Message
from sqlalchemy.ext.asyncio import AsyncSession

from app.config import get_settings
from app.i18n import t
from app.models import User
from app.services.referrals import active_campaigns, count_invites, referral_link

router = Router(name="referrals")


@router.message(Command("referrals"))
@router.message(F.text.in_({"🎁 الدعوات", "🎁 Referrals"}))
async def cmd_referrals(message: Message, session: AsyncSession) -> None:
    user = await session.get(User, message.from_user.id)
    lang = (user.language if user else None) or "ar"
    cfg = get_settings()
    link = referral_link(cfg.bot_username, message.from_user.id)
    stats = await count_invites(session, message.from_user.id)
    camps = await active_campaigns(session)
    progress = "—"
    if camps:
        progress = f"{stats['qualified']}/{camps[0].threshold}"
    text = (
        f"{t(lang, 'referrals_title')}\n\n"
        f"{t(lang, 'referral_link')}\n<code>{link}</code>\n\n"
        f"{t(lang, 'referral_stats', **stats)}\n"
        f"{t(lang, 'referral_progress', progress=progress)}"
    )
    kb = InlineKeyboardMarkup(
        inline_keyboard=[
            [
                InlineKeyboardButton(
                    text="📋 Copy",
                    copy_text=CopyTextButton(text=link),
                )
            ]
        ]
    )
    await message.answer(text, reply_markup=kb, parse_mode="HTML")
