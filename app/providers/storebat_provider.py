from __future__ import annotations

from decimal import Decimal
from typing import Any, Optional

from app.money import D
from app.providers.base import Provider, ProviderBalance, ProviderOrder, ProviderQuote
from app.storebat import StoreBatClient, StoreBatError


class StoreBatProvider(Provider):
    """Adapter: existing StoreBatClient behind the Provider interface."""

    def __init__(self, client: StoreBatClient) -> None:
        self._client = client
        self.last_balance_error: str = ""

    async def quote(self, product_id: int, quantity: int) -> ProviderQuote:
        q = await self._client.quote(product_id, quantity)
        return ProviderQuote(
            product_id=q.product_id,
            quantity=q.quantity,
            unit_price=D(q.unit_price),
            total=D(q.total),
            raw=q.raw,
        )

    async def buy(
        self, product_id: int, quantity: int, idempotency_key: str
    ) -> ProviderOrder:
        o = await self._client.create_order(product_id, quantity, idempotency_key)
        return ProviderOrder(
            order_id=o.order_id,
            status=o.status,
            delivery=list(o.delivery),
            cost=D(o.cost),
            raw=o.raw,
        )

    async def poll(self, remote_order_id: str) -> ProviderOrder:
        o = await self._client.get_order(remote_order_id)
        return ProviderOrder(
            order_id=o.order_id,
            status=o.status,
            delivery=list(o.delivery),
            cost=D(o.cost),
            raw=o.raw,
        )

    async def wait_until_delivered(
        self, remote_order_id: str, *, timeout: float = 120.0, interval: float = 2.0
    ) -> ProviderOrder:
        o = await self._client.wait_until_delivered(
            remote_order_id, timeout=timeout, interval=interval
        )
        return ProviderOrder(
            order_id=o.order_id,
            status=o.status,
            delivery=list(o.delivery),
            cost=D(o.cost),
            raw=o.raw,
        )

    async def balance(self) -> ProviderBalance:
        """
        ASSUMPTION: StoreBat may expose GET /balance or GET /me with a balance
        field. We probe both; if neither exists we report unavailable.
        """
        for path in ("/balance", "/me", "/wallet"):
            try:
                data = await self._client._request("GET", path)
                bal = _extract_balance(data)
                if bal is not None:
                    self.last_balance_error = ""
                    return ProviderBalance(available=bal, raw=data if isinstance(data, dict) else {})
            except StoreBatError as exc:
                self.last_balance_error = str(exc)
                if exc.status not in (404, 405, None):
                    # Auth/other errors — stop probing
                    if exc.status in (401, 403):
                        break
                continue
            except Exception as exc:
                self.last_balance_error = str(exc)
                continue
        reason = self.last_balance_error or "غير متاح عبر الـ API"
        return ProviderBalance(available=None, unavailable_reason=reason)

    async def aclose(self) -> None:
        await self._client.aclose()


def _extract_balance(data: Any) -> Optional[Decimal]:
    if not isinstance(data, dict):
        return None
    for key in ("balance", "available", "wallet_balance", "credit"):
        if key in data and data[key] is not None:
            return D(data[key])
    nested = data.get("data") or data.get("wallet") or data.get("account")
    if isinstance(nested, dict):
        for key in ("balance", "available", "wallet_balance", "credit"):
            if key in nested and nested[key] is not None:
                return D(nested[key])
    return None
