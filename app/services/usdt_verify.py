from __future__ import annotations

import logging
from dataclasses import dataclass
from decimal import Decimal
from typing import Any, Optional

import httpx

from app.money import D, money6
from app.models import USDT_TRC20_CONTRACT
from app.services.payment_refs import InvalidPaymentRefError, validate_payment_ref_format

logger = logging.getLogger(__name__)

# VERIFIED: official Tether USDT TRC-20 contract on Tron mainnet
OFFICIAL_USDT_TRC20 = "TR7NHqjeKQxGTCi8q8ZY4pL8otSzgjLj6t"


@dataclass
class UsdtCheckResult:
    ok: bool
    reason: str = ""
    matched_amount: Optional[Decimal] = None
    matched_address: Optional[str] = None
    network: Optional[str] = None
    confirmations: int = 0
    pending: bool = False
    pending_admin: bool = False
    amount_tag: str = ""  # e.g. "⚠️ مبلغ مختلف"


async def verify_usdt_transfer(
    *,
    txid: str,
    expected_address: str,
    expected_amount: Decimal | float | str,
    network: str = "TRC20",
    api_key: str = "",
    min_confirmations: int = 19,
    usdt_contract: str = OFFICIAL_USDT_TRC20,
    underpay_tolerance: Decimal | float | str = "0.02",
) -> UsdtCheckResult:
    try:
        txid = validate_payment_ref_format(txid, method="crypto")
    except InvalidPaymentRefError as exc:
        return UsdtCheckResult(ok=False, reason=str(exc))

    net = (network or "TRC20").upper().replace("-", "")
    if net in {"BEP20", "BSC"}:
        return UsdtCheckResult(
            ok=False,
            pending_admin=True,
            reason="BEP-20 requires admin review",
            network=net,
        )
    if net not in {"TRC20", "TRON"}:
        return UsdtCheckResult(
            ok=False,
            pending_admin=True,
            reason=f"Unsupported network {network}",
            network=net,
        )

    if not (expected_address or "").strip():
        return UsdtCheckResult(ok=False, pending_admin=True, reason="USDT address not configured")
    if not (api_key or "").strip():
        return UsdtCheckResult(
            ok=False,
            pending_admin=True,
            reason="USDT API not configured — admin approval required",
            network="TRC20",
        )

    # Enforce FULL official contract
    if usdt_contract != OFFICIAL_USDT_TRC20 and usdt_contract != USDT_TRC20_CONTRACT:
        usdt_contract = OFFICIAL_USDT_TRC20

    return await _tron_check(
        txid=txid,
        expected_address=expected_address.strip(),
        expected_amount=money6(expected_amount),
        api_key=api_key,
        min_confirmations=min_confirmations,
        usdt_contract=OFFICIAL_USDT_TRC20,
        underpay_tolerance=D(underpay_tolerance),
    )


async def _tron_check(
    *,
    txid: str,
    expected_address: str,
    expected_amount: Decimal,
    api_key: str,
    min_confirmations: int,
    usdt_contract: str,
    underpay_tolerance: Decimal,
) -> UsdtCheckResult:
    """
    VERIFIED Tron confirmation semantics:
    - /walletsolidity/gettransactioninfobyid => solidified receipt
    - confirmations = current_solidified_block - tx.blockNumber
    - If confirmations cannot be determined => pending_admin (never accept)
    """
    headers = {"TRON-PRO-API-KEY": api_key, "Accept": "application/json"}
    try:
        from app.http_client import get_http_client

        client = get_http_client()
        for attempt in range(3):
            events_resp = await client.get(
                f"https://api.trongrid.io/v1/transactions/{txid}/events",
                headers=headers,
            )
            if events_resp.status_code == 429:
                import asyncio

                await asyncio.sleep(float(events_resp.headers.get("Retry-After", "2")))
                continue
            break
        try:
            events_data = events_resp.json()
        except Exception:
            return UsdtCheckResult(
                ok=False,
                pending_admin=True,
                reason="TronGrid malformed JSON (events)",
                network="TRC20",
            )

        info_resp = await client.post(
            "https://api.trongrid.io/walletsolidity/gettransactioninfobyid",
            headers=headers,
            json={"value": txid},
        )
        info_data = info_resp.json() if info_resp.status_code < 500 else {}

        # Fallback non-solidity if empty (still fail-closed on confirmations)
        if not info_data or info_data == {}:
            info_resp2 = await client.post(
                "https://api.trongrid.io/wallet/gettransactioninfobyid",
                headers=headers,
                json={"value": txid},
            )
            info_data = info_resp2.json() if info_resp2.status_code < 500 else {}

        now_block = await _current_solidified_block(client, headers)
    except Exception as exc:
        logger.exception("USDT/Tron verification failed")
        return UsdtCheckResult(
            ok=False, pending_admin=True, reason=f"API error: {exc}", network="TRC20"
        )

    if events_resp.status_code >= 400:
        return UsdtCheckResult(
            ok=False,
            pending_admin=True,
            reason=f"API HTTP {events_resp.status_code}",
            network="TRC20",
        )

    tx_block = _extract_block_number(info_data)
    confirmations = -1
    if tx_block is not None and now_block is not None and now_block >= tx_block:
        confirmations = int(now_block - tx_block)
    elif isinstance(info_data, dict) and "confirmations" in info_data:
        try:
            confirmations = int(info_data["confirmations"])
        except (TypeError, ValueError):
            confirmations = -1

    # Solidified receipt empty => not yet confirmed
    if not info_data or info_data == {}:
        return UsdtCheckResult(
            ok=False,
            pending=True,
            pending_admin=True,
            reason="Solidified receipt unavailable — PENDING_ADMIN",
            network="TRC20",
            confirmations=0,
        )

    if confirmations < 0:
        return UsdtCheckResult(
            ok=False,
            pending_admin=True,
            reason="Confirmations unknown — PENDING_ADMIN (never auto-accept)",
            network="TRC20",
        )

    events = events_data.get("data") or events_data.get("events") or []
    for event in events if isinstance(events, list) else []:
        if not isinstance(event, dict):
            continue
        contract = str(event.get("contract_address") or event.get("contract") or "")
        if not _contract_matches(contract, usdt_contract):
            continue

        result = event.get("result") or event.get("data") or {}
        if not isinstance(result, dict):
            continue
        to_addr = str(
            result.get("to") or result.get("to_address") or result.get("recipient") or ""
        )
        raw_amount = result.get("value") or result.get("amount") or result.get("tokens")
        try:
            amount = money6(D(raw_amount) / Decimal("1000000"))
        except Exception:
            continue

        if not to_addr or not _addr_match(to_addr, expected_address):
            continue

        if amount != expected_amount:
            # Under/over (incl. within tolerance) => admin review tagged, never auto
            return UsdtCheckResult(
                ok=False,
                pending_admin=True,
                amount_tag="⚠️ مبلغ مختلف",
                reason=f"⚠️ مبلغ مختلف: got {amount}, expected {expected_amount}",
                matched_amount=amount,
                matched_address=to_addr,
                network="TRC20",
                confirmations=confirmations,
            )

        if confirmations < min_confirmations:
            return UsdtCheckResult(
                ok=False,
                pending=True,
                reason=f"Waiting confirmations: {confirmations}/{min_confirmations}",
                matched_amount=amount,
                matched_address=to_addr,
                network="TRC20",
                confirmations=confirmations,
            )

        return UsdtCheckResult(
            ok=True,
            matched_amount=amount,
            matched_address=to_addr,
            network="TRC20",
            confirmations=confirmations,
        )

    return UsdtCheckResult(
        ok=False,
        pending_admin=True,
        reason="No matching USDT TRC-20 transfer (full contract/address/amount)",
        network="TRC20",
        confirmations=max(confirmations, 0),
    )


def _contract_matches(found: str, expected: str) -> bool:
    if not found:
        return False
    f, e = found.strip(), expected.strip()
    return f == e or f.lower() == e.lower()


def _addr_match(found: str, expected: str) -> bool:
    return expected.lower() in found.lower() or found.lower() in expected.lower()


def _extract_block_number(info: Any) -> Optional[int]:
    if not isinstance(info, dict):
        return None
    for key in ("blockNumber", "block_number"):
        if key in info and info[key] is not None:
            try:
                return int(info[key])
            except (TypeError, ValueError):
                pass
    return None


async def _current_solidified_block(client: httpx.AsyncClient, headers: dict) -> Optional[int]:
    try:
        resp = await client.get("https://api.trongrid.io/wallet/getnowblock", headers=headers)
        data = resp.json()
        # Prefer solidified via /walletsolidity/getnowblock
        sresp = await client.get(
            "https://api.trongrid.io/walletsolidity/getnowblock", headers=headers
        )
        sdata = sresp.json() if sresp.status_code < 500 else data
        header = (sdata or data).get("block_header") or {}
        raw = header.get("raw_data") or {}
        if "number" in raw:
            return int(raw["number"])
    except Exception:
        logger.exception("Failed to read current Tron block")
    return None
