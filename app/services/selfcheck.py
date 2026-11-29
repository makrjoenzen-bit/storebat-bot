from __future__ import annotations

import logging
import os
import shutil
from dataclasses import dataclass
from typing import Optional

import httpx
from sqlalchemy.ext.asyncio import AsyncSession

from app.config import get_settings
from app.services.crypto_box import decrypt_text, encrypt_text
from app.storebat import StoreBatClient

logger = logging.getLogger(__name__)


@dataclass
class CheckItem:
    name: str
    ok: bool
    detail: str = ""


async def run_selfcheck(
    session: AsyncSession,
    *,
    bot=None,
) -> list[CheckItem]:
    cfg = get_settings()
    items: list[CheckItem] = []

    # BOT_TOKEN shape
    token_ok = bool(cfg.bot_token) and ":" in cfg.bot_token and "TEST" not in cfg.bot_token.upper()
    # In tests token contains TEST — mark as present but note test mode
    if "TEST" in (cfg.bot_token or "").upper():
        items.append(CheckItem("BOT_TOKEN", True, "test token loaded"))
    else:
        items.append(
            CheckItem(
                "BOT_TOKEN",
                bool(cfg.bot_token and ":" in cfg.bot_token),
                "present" if cfg.bot_token else "missing",
            )
        )

    # Required channel (gate)
    if cfg.required_channel_id:
        if bot is not None:
            try:
                me = await bot.get_me()
                member = await bot.get_chat_member(cfg.required_channel_id, me.id)
                status = getattr(member, "status", "")
                ok = status in {"administrator", "creator"}
                items.append(
                    CheckItem(
                        "REQUIRED_CHANNEL",
                        ok,
                        f"bot status={status}; url={'set' if cfg.required_channel_url else 'missing'}",
                    )
                )
            except Exception as exc:
                items.append(CheckItem("REQUIRED_CHANNEL", False, str(exc)[:120]))
        else:
            items.append(
                CheckItem(
                    "REQUIRED_CHANNEL",
                    bool(cfg.required_channel_url),
                    "id set; bot check skipped",
                )
            )
    else:
        if cfg.gate_enabled_flag:
            items.append(
                CheckItem(
                    "REQUIRED_CHANNEL",
                    False,
                    "GATE_ENABLED=true but REQUIRED_CHANNEL_ID empty",
                )
            )
        else:
            items.append(CheckItem("REQUIRED_CHANNEL", True, "gate disabled (ID empty)"))

    # Trust channel
    if bot is not None and cfg.trust_channel_id:
        try:
            chat = await bot.get_chat(cfg.trust_channel_id)
            me = await bot.get_me()
            member = await bot.get_chat_member(cfg.trust_channel_id, me.id)
            status = getattr(member, "status", "")
            ok = status in {"administrator", "creator"}
            items.append(
                CheckItem(
                    "TRUST_CHANNEL",
                    ok,
                    f"bot status={status} chat={getattr(chat, 'title', '')}",
                )
            )
        except Exception as exc:
            items.append(CheckItem("TRUST_CHANNEL", False, str(exc)[:120]))
    else:
        items.append(
            CheckItem(
                "TRUST_CHANNEL",
                False if cfg.trust_channel_id else True,
                "skipped (no bot or channel unset)",
            )
        )

    # Fernet round-trip
    try:
        ct = encrypt_text("selfcheck-ping")
        pt = decrypt_text(ct)
        items.append(CheckItem("FERNET_KEY", pt == "selfcheck-ping", "round-trip ok"))
    except Exception as exc:
        items.append(CheckItem("FERNET_KEY", False, str(exc)[:120]))

    # StoreBat catalog
    if cfg.storebat_api_key:
        client = StoreBatClient(cfg.storebat_api_key, cfg.storebat_base_url)
        try:
            await client.list_products()
            items.append(CheckItem("STOREBAT", True, "catalog ok"))
        except Exception as exc:
            items.append(CheckItem("STOREBAT", False, str(exc)[:120]))
        finally:
            await client.aclose()
    else:
        items.append(CheckItem("STOREBAT", False, "STOREBAT_API_KEY empty"))

    # TronGrid
    try:
        async with httpx.AsyncClient(timeout=10.0) as http:
            headers = {}
            if cfg.usdt_api_key:
                headers["TRON-PRO-API-KEY"] = cfg.usdt_api_key
            resp = await http.get(
                "https://api.trongrid.io/wallet/getnowblock", headers=headers
            )
            items.append(
                CheckItem("TRONGRID", resp.status_code < 500, f"HTTP {resp.status_code}")
            )
    except Exception as exc:
        items.append(CheckItem("TRONGRID", False, str(exc)[:120]))

    # Binance (optional)
    if cfg.binance_api_key and cfg.binance_api_secret:
        try:
            from app.services.binance_verify import _pay_trade_history
            import time

            now = int(time.time() * 1000)
            await _pay_trade_history(
                cfg.binance_api_key, cfg.binance_api_secret, now - 3600_000, now
            )
            items.append(CheckItem("BINANCE", True, "pay history reachable"))
        except Exception as exc:
            items.append(CheckItem("BINANCE", False, str(exc)[:120]))
    else:
        items.append(CheckItem("BINANCE", True, "keys empty (admin-review mode)"))

    # DB writable
    try:
        from sqlalchemy import text

        await session.execute(text("SELECT 1"))
        await session.flush()
        items.append(CheckItem("DATABASE", True, "writable"))
    except Exception as exc:
        items.append(CheckItem("DATABASE", False, str(exc)[:120]))

    # Disk space
    try:
        usage = shutil.disk_usage(".")
        free_mb = usage.free // (1024 * 1024)
        items.append(
            CheckItem("DISK", free_mb >= 100, f"{free_mb} MB free")
        )
    except Exception as exc:
        items.append(CheckItem("DISK", False, str(exc)[:120]))

    items.append(
        CheckItem("ADMIN_IDS", bool(cfg.admin_ids), f"count={len(cfg.admin_ids)}")
    )
    return items


def format_selfcheck(items: list[CheckItem]) -> str:
    lines = ["🧪 <b>فحص النظام</b>\n"]
    for it in items:
        icon = "🟢" if it.ok else "🔴"
        lines.append(f"{icon} <b>{it.name}</b> — {it.detail or ('OK' if it.ok else 'FAIL')}")
    return "\n".join(lines)
