#!/usr/bin/env python3
"""
Manual live smoke test — NOT part of pytest.
With real keys in .env, checks StoreBat catalog+quote, TronGrid,
Binance auth, Trust Channel post permission. No purchases.
"""
from __future__ import annotations

import asyncio
import os
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from dotenv import load_dotenv

load_dotenv(ROOT / ".env")


def _ok(name: str, passed: bool, detail: str = "") -> None:
    flag = "PASS" if passed else "FAIL"
    print(f"[{flag}] {name}" + (f" — {detail}" if detail else ""))


async def main() -> int:
    from app.config import get_settings
    from app.storebat import StoreBatClient
    import httpx

    get_settings.cache_clear()
    cfg = get_settings()
    fails = 0

    # StoreBat catalog + quote
    if not cfg.storebat_api_key:
        _ok("StoreBat catalog", False, "STOREBAT_API_KEY empty")
        fails += 1
    else:
        client = StoreBatClient(cfg.storebat_api_key, cfg.storebat_base_url)
        try:
            products = await client.list_products()
            _ok("StoreBat catalog", True, f"{len(products)} products")
            if products:
                pid = products[0].id
                quote = await client.quote(pid, 1)
                _ok("StoreBat quote", True, f"product={pid} unit={quote.unit_price}")
            else:
                _ok("StoreBat quote", False, "empty catalog")
                fails += 1
        except Exception as exc:
            _ok("StoreBat", False, str(exc)[:160])
            fails += 1
        finally:
            await client.aclose()

    # TronGrid
    try:
        headers = {}
        if cfg.usdt_api_key:
            headers["TRON-PRO-API-KEY"] = cfg.usdt_api_key
        async with httpx.AsyncClient(timeout=15.0) as http:
            r = await http.get("https://api.trongrid.io/wallet/getnowblock", headers=headers)
            _ok("TronGrid", r.status_code < 500, f"HTTP {r.status_code}")
            if r.status_code >= 500:
                fails += 1
    except Exception as exc:
        _ok("TronGrid", False, str(exc)[:160])
        fails += 1

    # Binance Pay history auth
    if cfg.binance_api_key and cfg.binance_api_secret:
        try:
            import time
            from app.services.binance_verify import _pay_trade_history

            now = int(time.time() * 1000)
            data = await _pay_trade_history(
                cfg.binance_api_key, cfg.binance_api_secret, now - 3_600_000, now
            )
            _ok("Binance Pay history", isinstance(data, dict), "auth ok")
        except Exception as exc:
            _ok("Binance Pay history", False, str(exc)[:160])
            fails += 1
    else:
        _ok("Binance Pay history", True, "skipped (keys empty)")

    # Trust channel permission
    if cfg.bot_token and cfg.trust_channel_id:
        try:
            from aiogram import Bot

            bot = Bot(cfg.bot_token)
            try:
                me = await bot.get_me()
                member = await bot.get_chat_member(cfg.trust_channel_id, me.id)
                status = getattr(member, "status", "")
                ok = status in {"administrator", "creator"}
                _ok("Trust Channel permission", ok, f"status={status}")
                if not ok:
                    fails += 1
            finally:
                await bot.session.close()
        except Exception as exc:
            _ok("Trust Channel permission", False, str(exc)[:160])
            fails += 1
    else:
        _ok("Trust Channel permission", True, "skipped (token/channel unset)")

    # Fernet
    try:
        os.environ.setdefault("FERNET_KEY", cfg.fernet_key)
        from app.services.crypto_box import decrypt_text, encrypt_text

        assert decrypt_text(encrypt_text("ping")) == "ping"
        _ok("FERNET round-trip", True)
    except Exception as exc:
        _ok("FERNET round-trip", False, str(exc)[:160])
        fails += 1

    print("---")
    print("ALL PASS" if fails == 0 else f"{fails} FAIL(s)")
    return 1 if fails else 0


if __name__ == "__main__":
    raise SystemExit(asyncio.run(main()))
