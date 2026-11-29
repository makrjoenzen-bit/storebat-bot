from __future__ import annotations

from typing import Optional

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.config import get_settings
from app.models import (
    SETTING_BINANCE_ENABLED,
    SETTING_BINANCE_PAY_ID,
    SETTING_CRYPTO_ENABLED,
    SETTING_LANG,
    SETTING_SHAM_ACCOUNT,
    SETTING_SHAM_ENABLED,
    SETTING_SHAM_QR_FILE_ID,
    SETTING_SUPPORT_ENABLED,
    SETTING_SUPPORT_USERNAME,
    SETTING_SYP_RATE,
    SETTING_TRUST_CHANNEL_ID,
    SETTING_USDT_ADDRESS,
    AppSetting,
)

DEFAULTS: dict[str, str] = {
    SETTING_SHAM_ACCOUNT: "",
    SETTING_SHAM_QR_FILE_ID: "",
    SETTING_SYP_RATE: "0",
    SETTING_BINANCE_PAY_ID: "",
    SETTING_USDT_ADDRESS: "",
    SETTING_TRUST_CHANNEL_ID: "",
    SETTING_SUPPORT_USERNAME: "",
    SETTING_SHAM_ENABLED: "1",
    SETTING_BINANCE_ENABLED: "1",
    SETTING_CRYPTO_ENABLED: "1",
    SETTING_SUPPORT_ENABLED: "1",
    SETTING_LANG: "ar",
}


async def get_setting(session: AsyncSession, key: str, default: str = "") -> str:
    row = await session.get(AppSetting, key)
    if row is None:
        return DEFAULTS.get(key, default)
    return row.value


async def set_setting(session: AsyncSession, key: str, value: str) -> None:
    row = await session.get(AppSetting, key)
    if row is None:
        session.add(AppSetting(key=key, value=value))
    else:
        row.value = value
    await session.flush()


async def get_all_settings(session: AsyncSession) -> dict[str, str]:
    result = await session.execute(select(AppSetting))
    stored = {row.key: row.value for row in result.scalars().all()}
    merged = dict(DEFAULTS)
    merged.update(stored)
    cfg = get_settings()
    if not merged.get(SETTING_TRUST_CHANNEL_ID):
        merged[SETTING_TRUST_CHANNEL_ID] = cfg.trust_channel_id or ""
    if not merged.get(SETTING_SUPPORT_USERNAME):
        merged[SETTING_SUPPORT_USERNAME] = cfg.support_username or ""
    if not merged.get(SETTING_LANG):
        merged[SETTING_LANG] = cfg.lang or "ar"
    return merged


def is_truthy(value: str) -> bool:
    return value.strip().lower() in {"1", "true", "yes", "on"}


async def enabled_payment_methods(session: AsyncSession) -> dict[str, bool]:
    settings = await get_all_settings(session)
    return {
        "sham_cash": is_truthy(settings.get(SETTING_SHAM_ENABLED, "1")),
        "binance": is_truthy(settings.get(SETTING_BINANCE_ENABLED, "1")),
        "crypto": is_truthy(settings.get(SETTING_CRYPTO_ENABLED, "1")),
        "support": is_truthy(settings.get(SETTING_SUPPORT_ENABLED, "1")),
    }


async def resolve_trust_channel_id(session: AsyncSession) -> Optional[int]:
    raw = await get_setting(session, SETTING_TRUST_CHANNEL_ID)
    if not raw:
        raw = get_settings().trust_channel_id
    if not raw:
        return None
    try:
        return int(raw)
    except ValueError:
        return None
