from __future__ import annotations

from typing import Optional

from aiogram.types import InlineKeyboardButton
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.config import get_settings
from app.security.html_safe import h

# key -> (unicode fallback, custom_emoji_id | None)
# IDs may be overridden from DB later via /seticon
ICON_REGISTRY: dict[str, tuple[str, Optional[str]]] = {
    "shop": ("🛍", None),
    "orders": ("📋", None),
    "referrals": ("🎁", None),
    "lang": ("🌐", None),
    "support": ("💬", None),
    "pay": ("💳", None),
    "sham": ("💚", None),
    "binance": ("💛", None),
    "crypto": ("💎", None),
    "ok": ("✅", None),
    "cancel": ("❌", None),
    "back": ("↩️", None),
    "notify": ("🔔", None),
    "soldout": ("🚫", None),
}

_runtime_ids: dict[str, str] = {}
_disabled_by_error = False


def bind_icon(key: str, custom_emoji_id: str) -> None:
    _runtime_ids[key] = custom_emoji_id


async def load_bindings(session: AsyncSession) -> None:
    from app.models import IconBinding

    rows = (await session.execute(select(IconBinding))).scalars().all()
    for row in rows:
        if row.key in ICON_REGISTRY:
            _runtime_ids[row.key] = row.custom_emoji_id


async def persist_binding(session: AsyncSession, key: str, custom_emoji_id: str) -> None:
    from app.models import IconBinding

    if key not in ICON_REGISTRY:
        raise KeyError(key)
    row = await session.get(IconBinding, key)
    if row is None:
        session.add(IconBinding(key=key, custom_emoji_id=custom_emoji_id))
    else:
        row.custom_emoji_id = custom_emoji_id
    bind_icon(key, custom_emoji_id)
    await session.flush()


def list_bindings() -> dict[str, tuple[str, Optional[str]]]:
    out = {}
    for k, (fb, default_id) in ICON_REGISTRY.items():
        out[k] = (fb, _runtime_ids.get(k) or default_id)
    return out


def _effective_id(key: str) -> Optional[str]:
    global _disabled_by_error
    cfg = get_settings()
    if not cfg.custom_emoji_enabled or _disabled_by_error:
        return None
    fb, default_id = ICON_REGISTRY.get(key, ("•", None))
    return _runtime_ids.get(key) or default_id


def icon_html(key: str) -> str:
    fb, _ = ICON_REGISTRY.get(key, ("•", None))
    eid = _effective_id(key)
    if eid:
        return f'<tg-emoji emoji-id="{h(eid)}">{h(fb)}</tg-emoji>'
    return fb


def strip_leading_emoji(text: str) -> str:
    """Remove a leading emoji/symbol so button text doesn't duplicate icon."""
    if not text:
        return text
    # Drop first grapheme-ish if it's a known fallback or symbol
    for fb, _ in ICON_REGISTRY.values():
        if text.startswith(fb):
            return text[len(fb) :].lstrip(" —-|")
    return text


def btn(
    key: str,
    text: str,
    *,
    callback_data: str | None = None,
    url: str | None = None,
    style: str | None = None,
) -> InlineKeyboardButton:
    """
    Build InlineKeyboardButton with optional icon_custom_emoji_id (Bot API 9.4+).
    If aiogram version lacks the field, kwargs are filtered.
    """
    eid = _effective_id(key)
    label = strip_leading_emoji(text) if eid else text
    kwargs: dict = {"text": label}
    if callback_data is not None:
        assert len(callback_data.encode("utf-8")) <= 64, f"callback_data too long: {callback_data}"
        kwargs["callback_data"] = callback_data
    if url is not None:
        kwargs["url"] = url
    # Try newer aiogram fields; ignore if unsupported
    if eid:
        kwargs["icon_custom_emoji_id"] = eid
    if style in {"primary", "success", "danger"}:
        kwargs["style"] = style
    try:
        return InlineKeyboardButton(**kwargs)
    except TypeError:
        kwargs.pop("icon_custom_emoji_id", None)
        kwargs.pop("style", None)
        kwargs["text"] = text  # restore full text with unicode emoji
        return InlineKeyboardButton(**kwargs)


def disable_custom_emoji(reason: str = "") -> None:
    global _disabled_by_error
    _disabled_by_error = True


def custom_emoji_allowed_in_channel() -> bool:
    cfg = get_settings()
    return bool(cfg.custom_emoji_enabled and cfg.custom_emoji_in_channel and not _disabled_by_error)
