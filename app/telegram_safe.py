from __future__ import annotations

import asyncio
import logging
from typing import Any, Optional

from aiogram import Bot
from aiogram.exceptions import TelegramBadRequest, TelegramForbiddenError, TelegramRetryAfter
from aiogram.types import InlineKeyboardMarkup

logger = logging.getLogger(__name__)

_MAX_TEXT = 4096
_MAX_CAPTION = 1024


def _chunks(text: str, size: int = _MAX_TEXT) -> list[str]:
    if len(text) <= size:
        return [text]
    return [text[i : i + size] for i in range(0, len(text), size)]


async def safe_send_message(
    bot: Bot,
    chat_id: int,
    text: str,
    *,
    reply_markup: Optional[InlineKeyboardMarkup] = None,
    parse_mode: str | None = "HTML",
    mark_blocked: Optional[callable] = None,
) -> bool:
    """Send with RetryAfter / Forbidden / length handling. Returns False if blocked."""
    parts = _chunks(text)
    for i, part in enumerate(parts):
        kb = reply_markup if i == len(parts) - 1 else None
        for attempt in range(3):
            try:
                await bot.send_message(
                    chat_id, part, reply_markup=kb, parse_mode=parse_mode
                )
                break
            except TelegramRetryAfter as exc:
                await asyncio.sleep(float(exc.retry_after) + 0.5)
            except TelegramForbiddenError:
                if mark_blocked:
                    await mark_blocked(chat_id)
                return False
            except TelegramBadRequest as exc:
                msg = str(exc).lower()
                if "message is not modified" in msg:
                    return True
                if "custom emoji" in msg or "emoji_id" in msg or "tg-emoji" in msg:
                    # Per-send fallback: strip custom emoji tags once
                    import re

                    plain = re.sub(
                        r'<tg-emoji emoji-id="[^"]*">(.*?)</tg-emoji>',
                        r"\1",
                        part,
                        flags=re.I,
                    )
                    try:
                        await bot.send_message(
                            chat_id, plain, reply_markup=kb, parse_mode=parse_mode
                        )
                        from app.ui.icons import disable_custom_emoji

                        disable_custom_emoji(str(exc))
                        break
                    except Exception:
                        pass
                if "can't parse entities" in msg or "can't find end" in msg:
                    await bot.send_message(chat_id, part, reply_markup=kb, parse_mode=None)
                    break
                logger.warning("BadRequest send: %s", exc)
                return False
            except Exception:
                logger.exception("safe_send_message failed")
                if attempt == 2:
                    return False
                await asyncio.sleep(0.5)
    return True


async def safe_edit_text(message: Any, text: str, **kwargs: Any) -> bool:
    try:
        await message.edit_text(text, **kwargs)
        return True
    except TelegramBadRequest as exc:
        msg = str(exc).lower()
        if "message is not modified" in msg:
            return True
        if "message to edit not found" in msg or "message can't be edited" in msg:
            try:
                await message.answer(text, **{k: v for k, v in kwargs.items() if k != "reply_markup"} | {"reply_markup": kwargs.get("reply_markup")})
            except Exception:
                pass
            return False
        logger.warning("edit_text BadRequest: %s", exc)
        return False
    except Exception:
        logger.exception("safe_edit_text failed")
        return False


async def safe_callback_answer(callback: Any, text: str = "", **kwargs: Any) -> None:
    try:
        await callback.answer(text, **kwargs)
    except TelegramBadRequest as exc:
        if "query is too old" in str(exc).lower() or "query id is invalid" in str(exc).lower():
            return
        logger.debug("callback answer: %s", exc)
    except Exception:
        pass
