from __future__ import annotations

import asyncio
import logging
import signal

from aiogram import Bot, Dispatcher
from aiogram.client.default import DefaultBotProperties
from aiogram.enums import ParseMode
from aiogram.fsm.storage.memory import MemoryStorage

from app.config import get_settings
from app.db import SessionLocal, init_db
from app.handlers import setup_routers
from app.logging_setup import setup_logging
from app.middlewares.channel_gate import ChannelGateMiddleware
from app.middlewares.db import DbSessionMiddleware
from app.middlewares.errors import GlobalErrorMiddleware
from app.middlewares.rate_limit import RateLimitBanMiddleware
from app.models import (
    SETTING_LANG,
    SETTING_SUPPORT_USERNAME,
    SETTING_TRUST_CHANNEL_ID,
)
from app.services.settings_svc import set_setting

setup_logging()
logger = logging.getLogger("store-bot")


async def seed_settings_from_env() -> None:
    cfg = get_settings()
    async with SessionLocal() as session:
        if cfg.trust_channel_id:
            await set_setting(session, SETTING_TRUST_CHANNEL_ID, str(cfg.trust_channel_id))
        if cfg.support_username:
            await set_setting(session, SETTING_SUPPORT_USERNAME, cfg.support_username)
        if cfg.lang:
            await set_setting(session, SETTING_LANG, cfg.lang)
        await session.commit()


async def main() -> None:
    cfg = get_settings()
    from app.instance_lock import acquire_instance_lock

    acquire_instance_lock("./data/bot.lock")
    await init_db()
    await seed_settings_from_env()
    try:
        from app.ui.icons import load_bindings

        async with SessionLocal() as _icon_sess:
            await load_bindings(_icon_sess)
    except Exception:
        logger.exception("icon bindings load failed")

    bot = Bot(
        token=cfg.bot_token,
        default=DefaultBotProperties(parse_mode=ParseMode.HTML),
    )
    dp = Dispatcher(storage=MemoryStorage())
    dp.update.middleware(GlobalErrorMiddleware())
    dp.update.middleware(DbSessionMiddleware())
    dp.update.middleware(RateLimitBanMiddleware())
    dp.update.middleware(ChannelGateMiddleware())
    setup_routers(dp)

    # Channel admin check (once)
    try:
        from app.db import SessionLocal as _SL
        from app.services.channel_gate import ensure_bot_is_channel_admin

        async with _SL() as _sess:
            await ensure_bot_is_channel_admin(bot, _sess)
            await _sess.commit()
    except Exception:
        logger.exception("channel admin startup check failed")

    admin_task = None
    if cfg.admin_bot_token:
        admin_bot = Bot(
            token=cfg.admin_bot_token,
            default=DefaultBotProperties(parse_mode=ParseMode.HTML),
        )
        admin_dp = Dispatcher(storage=MemoryStorage())
        admin_dp.update.middleware(GlobalErrorMiddleware())
        admin_dp.update.middleware(DbSessionMiddleware())
        admin_dp.update.middleware(RateLimitBanMiddleware())
        from app.handlers import admin as admin_handlers

        admin_dp.include_router(admin_handlers.router)

        async def run_admin() -> None:
            logger.info("Admin bot polling started")
            await admin_dp.start_polling(admin_bot)

        admin_task = asyncio.create_task(run_admin())

    me = await bot.get_me()
    logger.info("Bot @%s started (admins=%s)", me.username, cfg.admin_ids)
    logger.info("/health ok bot=@%s", me.username)

    from app.handlers.payment import resume_stuck_orders
    from app.services.backup import backup_loop
    from app.services.escalation import escalation_loop
    from app.services.expiry import expiry_loop

    try:
        await resume_stuck_orders(bot)
    except Exception:
        logger.exception("Failed to resume stuck orders")

    from app.telegram_safe import safe_send_message

    async def _notify_user(user_id: int, text: str) -> None:
        await safe_send_message(bot, user_id, text, parse_mode=None)

    async def _notify_admin(admin_id: int, text: str, reply_markup: object) -> None:
        await safe_send_message(
            bot, admin_id, text, reply_markup=reply_markup, parse_mode="HTML"
        )

    stop_bg = asyncio.Event()
    bg_tasks = [
        asyncio.create_task(expiry_loop(_notify_user, stop_event=stop_bg)),
        asyncio.create_task(
            escalation_loop(cfg.admin_ids, _notify_admin, stop_event=stop_bg)
        ),
        asyncio.create_task(backup_loop(bot, stop_event=stop_bg)),
    ]

    loop = asyncio.get_running_loop()
    for sig in (signal.SIGINT, signal.SIGTERM):
        try:
            loop.add_signal_handler(sig, stop_bg.set)
        except (NotImplementedError, RuntimeError):
            # Windows: signal handlers limited
            pass

    def _bg_done(task: asyncio.Task) -> None:
        try:
            exc = task.exception()
        except asyncio.CancelledError:
            return
        if exc:
            logger.exception("Background task crashed: %s", task.get_name(), exc_info=exc)

    for t in bg_tasks:
        t.add_done_callback(_bg_done)

    try:
        await dp.start_polling(bot)
    except Exception as exc:
        if "Conflict" in type(exc).__name__ or "Conflict" in str(exc):
            logger.error(
                "TelegramConflictError: another getUpdates process is running "
                "with this token. Stop the other instance."
            )
        raise
    finally:
        logger.info("Graceful shutdown…")
        stop_bg.set()
        for t in bg_tasks:
            t.cancel()
        if admin_task:
            admin_task.cancel()
        await bot.session.close()
        try:
            from app.http_client import close_http_client

            await close_http_client()
        except Exception:
            logger.exception("http client close failed")
        logger.info("/health shutdown complete")


if __name__ == "__main__":
    asyncio.run(main())
