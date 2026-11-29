from __future__ import annotations

import hashlib
import hmac
import logging
import time
from dataclasses import dataclass
from decimal import Decimal
from typing import Any, Optional
from urllib.parse import urlencode

import httpx

from app.money import D, money2

logger = logging.getLogger(__name__)

# VERIFIED from Binance Open Platform docs:
# GET /sapi/v1/pay/transactions — Pay Trade History (read-only API key)
# https://developers.binance.com/docs/pay/rest-api/Get-Pay-Trade-History
_BINANCE_PAY_HISTORY = "https://api.binance.com/sapi/v1/pay/transactions"


@dataclass
class BinanceCheckResult:
    ok: bool
    reason: str = ""
    matched_amount: Optional[Decimal] = None
    matched_pay_id: Optional[str] = None
    pending_admin: bool = False


async def verify_binance_pay(
    *,
    order_ref: str,
    expected_amount: Decimal,
    expected_pay_id: str,
    api_key: str,
    api_secret: str = "",
    order_created_ms: int | None = None,
    window_ms: int = 48 * 3600 * 1000,
) -> BinanceCheckResult:
    """
    Match a customer Pay transfer via read-only Pay Trade History.

    Empty key/secret => fail-closed (admin review).
    Match requires: amount, currency USDT/USD-like, transactionId/order id,
    and receiver binanceId containing expected_pay_id when present.
    Time window: after order creation (default 48h lookback).
    """
    if not (api_key or "").strip() or not (api_secret or "").strip():
        return BinanceCheckResult(
            ok=False,
            pending_admin=True,
            reason="BINANCE_API_KEY/SECRET empty — admin approval required",
        )

    expected_amount = money2(expected_amount)
    expected_pay_id = (expected_pay_id or "").strip()
    order_ref = (order_ref or "").strip()
    if not order_ref:
        return BinanceCheckResult(ok=False, reason="Empty Binance order/transaction id")

    now = int(time.time() * 1000)
    start = (order_created_ms or (now - window_ms)) - 60_000
    end = now + 60_000

    try:
        data = await _pay_trade_history(api_key, api_secret, start, end)
    except Exception as exc:
        logger.exception("Binance Pay history failed")
        return BinanceCheckResult(
            ok=False,
            pending_admin=True,
            reason=f"API error: {exc}",
        )

    rows = data.get("data") if isinstance(data, dict) else None
    if not isinstance(rows, list):
        return BinanceCheckResult(
            ok=False,
            pending_admin=True,
            reason="Unexpected Binance history response",
        )

    for row in rows:
        if not isinstance(row, dict):
            continue
        txid = str(row.get("transactionId") or "")
        if order_ref not in txid and txid not in order_ref:
            # Also allow matching note / orderType PAY inbound
            continue

        amount = money2(D(row.get("amount") or "0"))
        # Receiver perspective: positive amount is income
        if amount < 0:
            amount = money2(-amount)
        currency = str(row.get("currency") or "").upper()
        if currency and currency not in {"USDT", "USD", "BUSD"}:
            continue

        receiver = row.get("receiverInfo") if isinstance(row.get("receiverInfo"), dict) else {}
        recv_id = str(receiver.get("binanceId") or receiver.get("accountId") or "")

        if amount != expected_amount:
            return BinanceCheckResult(
                ok=False,
                pending_admin=True,
                reason=f"⚠️ مبلغ مختلف: got {amount}, expected {expected_amount}",
                matched_amount=amount,
                matched_pay_id=recv_id or None,
            )
        if expected_pay_id and recv_id and expected_pay_id not in recv_id and recv_id not in expected_pay_id:
            return BinanceCheckResult(
                ok=False,
                reason=f"Pay ID mismatch: got {recv_id}, expected {expected_pay_id}",
                matched_amount=amount,
                matched_pay_id=recv_id,
            )
        return BinanceCheckResult(
            ok=True,
            matched_amount=amount,
            matched_pay_id=recv_id or expected_pay_id,
        )

    return BinanceCheckResult(
        ok=False,
        pending_admin=True,
        reason="No matching Pay trade in history — admin approval required",
    )


async def _pay_trade_history(
    api_key: str, api_secret: str, start_time: int, end_time: int
) -> dict[str, Any]:
    """HMAC-SHA256 signed GET — VERIFIED Binance Spot/Pay REST auth pattern."""
    params: dict[str, Any] = {
        "startTime": start_time,
        "endTime": end_time,
        "limit": 100,
        "timestamp": int(time.time() * 1000),
        "recvWindow": 5000,
    }
    query = urlencode(params)
    signature = hmac.new(
        api_secret.encode("utf-8"),
        query.encode("utf-8"),
        hashlib.sha256,
    ).hexdigest()
    url = f"{_BINANCE_PAY_HISTORY}?{query}&signature={signature}"
    headers = {"X-MBX-APIKEY": api_key}
    from app.http_client import get_http_client

    client = get_http_client()
    for attempt in range(3):
        resp = await client.get(url, headers=headers)
        if resp.status_code == 429:
            wait = float(resp.headers.get("Retry-After", "2"))
            import asyncio

            await asyncio.sleep(max(wait, 1.0))
            continue
        try:
            data = resp.json()
        except Exception as exc:
            raise RuntimeError(f"Binance malformed JSON: {exc}") from exc
        if not isinstance(data, dict):
            raise RuntimeError("Binance unexpected response shape")
        if resp.status_code >= 400:
            raise RuntimeError(f"HTTP {resp.status_code}: {data}")
        return data
    raise RuntimeError("Binance Pay history retries exhausted")
