from __future__ import annotations

from abc import ABC, abstractmethod
from dataclasses import dataclass, field
from decimal import Decimal
from typing import Any, Optional


@dataclass
class ProviderQuote:
    product_id: int
    quantity: int
    unit_price: Decimal
    total: Decimal
    raw: dict[str, Any] = field(default_factory=dict)


@dataclass
class ProviderOrder:
    order_id: str
    status: str
    delivery: list[str] = field(default_factory=list)
    cost: Decimal = Decimal("0")
    raw: dict[str, Any] = field(default_factory=dict)


@dataclass
class ProviderBalance:
    available: Optional[Decimal]
    raw: dict[str, Any] = field(default_factory=dict)
    unavailable_reason: str = ""


class Provider(ABC):
    """Abstract reseller/supplier interface used by fulfillment services."""

    @abstractmethod
    async def quote(self, product_id: int, quantity: int) -> ProviderQuote:
        ...

    @abstractmethod
    async def buy(
        self, product_id: int, quantity: int, idempotency_key: str
    ) -> ProviderOrder:
        ...

    @abstractmethod
    async def poll(self, remote_order_id: str) -> ProviderOrder:
        ...

    async def wait_until_delivered(
        self, remote_order_id: str, *, timeout: float = 120.0, interval: float = 2.0
    ) -> ProviderOrder:
        import asyncio

        deadline = asyncio.get_event_loop().time() + timeout
        last: Optional[ProviderOrder] = None
        while asyncio.get_event_loop().time() < deadline:
            last = await self.poll(remote_order_id)
            status = last.status.lower()
            if status in {"delivered", "completed", "success", "done"}:
                return last
            if status in {"failed", "cancelled", "refunded", "rejected"}:
                raise RuntimeError(f"Provider order ended with status={last.status}")
            if last.delivery:
                return last
            await asyncio.sleep(interval)
        raise TimeoutError(f"Timed out waiting for provider order {remote_order_id}")

    async def balance(self) -> ProviderBalance:
        return ProviderBalance(
            available=None,
            unavailable_reason="غير متاح عبر الـ API",
        )

    async def aclose(self) -> None:
        return None
