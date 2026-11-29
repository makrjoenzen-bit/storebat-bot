from __future__ import annotations

import asyncio
import json
import logging
from dataclasses import dataclass, field
from typing import Any, Optional

import httpx

logger = logging.getLogger(__name__)


class StoreBatError(Exception):
    def __init__(self, message: str, *, status: int | None = None, payload: Any = None):
        super().__init__(message)
        self.status = status
        self.payload = payload


class StoreBatLowBalanceError(StoreBatError):
    """Raised when reseller wallet cannot cover the purchase."""


@dataclass
class StoreBatProduct:
    id: int
    name: str
    price: float
    stock: int
    description: str = ""
    warranty: str = ""
    raw: dict[str, Any] = field(default_factory=dict)


@dataclass
class StoreBatQuote:
    product_id: int
    quantity: int
    unit_price: float
    total: float
    raw: dict[str, Any] = field(default_factory=dict)


@dataclass
class StoreBatOrder:
    order_id: str
    status: str
    delivery: list[str] = field(default_factory=list)
    cost: float = 0.0
    raw: dict[str, Any] = field(default_factory=dict)


def _raw_json(payload: Any) -> str:
    try:
        return json.dumps(payload, ensure_ascii=False, default=str)
    except Exception:
        return repr(payload)


def _log_parse_error(context: str, raw: Any) -> None:
    """Always dump the raw StoreBat payload when field names / shape surprise us."""
    logger.exception("StoreBat parse error (%s); raw JSON: %s", context, _raw_json(raw))


def _as_float(value: Any, default: float = 0.0) -> float:
    try:
        return float(value)
    except (TypeError, ValueError):
        return default


def _as_int(value: Any, default: int = 0) -> int:
    try:
        return int(value)
    except (TypeError, ValueError):
        return default


def _delivery_list(payload: dict[str, Any]) -> list[str]:
    delivery = payload.get("delivery") or payload.get("credentials") or []
    if isinstance(delivery, str):
        delivery = [delivery]
    if not isinstance(delivery, list):
        raise TypeError(f"delivery must be list|str, got {type(delivery).__name__}")
    return [str(x) for x in delivery]


def normalize_product(item: dict[str, Any]) -> StoreBatProduct:
    try:
        if not isinstance(item, dict):
            raise TypeError(f"product item must be dict, got {type(item).__name__}")
        pid = item.get("id") or item.get("product_id")
        if pid is None:
            raise KeyError("missing id/product_id")
        return StoreBatProduct(
            id=_as_int(pid),
            name=str(item.get("name") or item.get("title") or f"Product {pid}"),
            price=_as_float(
                item.get("price") or item.get("cost") or item.get("reseller_price")
            ),
            stock=_as_int(item.get("stock") or item.get("available") or item.get("quantity")),
            description=str(item.get("description") or item.get("desc") or ""),
            warranty=str(item.get("warranty") or item.get("guarantee") or ""),
            raw=item,
        )
    except Exception as exc:
        _log_parse_error("normalize_product", item)
        raise StoreBatError(
            f"Failed to parse StoreBat product: {exc}",
            payload=item,
        ) from exc


def parse_quote(data: dict[str, Any], *, product_id: int, quantity: int) -> StoreBatQuote:
    try:
        payload = data.get("quote") or data.get("data") or data
        if not isinstance(payload, dict):
            raise TypeError(f"quote payload must be dict, got {type(payload).__name__}")
        return StoreBatQuote(
            product_id=_as_int(payload.get("product_id"), product_id),
            quantity=_as_int(payload.get("quantity"), quantity),
            unit_price=_as_float(
                payload.get("unit_price") or payload.get("price") or payload.get("cost")
            ),
            total=_as_float(payload.get("total") or payload.get("amount")),
            raw=data,
        )
    except StoreBatError:
        raise
    except Exception as exc:
        _log_parse_error("quote", data)
        raise StoreBatError(
            f"Failed to parse StoreBat quote: {exc}",
            payload=data,
        ) from exc


def parse_order(data: dict[str, Any], *, fallback_order_id: str = "") -> StoreBatOrder:
    try:
        payload = data.get("order") or data.get("data") or data
        if not isinstance(payload, dict):
            raise TypeError(f"order payload must be dict, got {type(payload).__name__}")
        delivery = _delivery_list(payload)
        order_id = str(
            payload.get("order_id")
            or payload.get("id")
            or payload.get("remote_order_id")
            or fallback_order_id
            or ""
        )
        return StoreBatOrder(
            order_id=order_id,
            status=str(payload.get("status") or data.get("status") or "pending"),
            delivery=delivery,
            cost=_as_float(payload.get("cost") or payload.get("total")),
            raw=data,
        )
    except StoreBatError:
        raise
    except Exception as exc:
        _log_parse_error("order", data)
        raise StoreBatError(
            f"Failed to parse StoreBat order: {exc}",
            payload=data,
        ) from exc



class StoreBatClient:
    """Async StoreBat Reseller API client."""

    def __init__(
        self,
        api_key: str,
        base_url: str = "https://batmanbot.store/api/reseller",
        timeout: float = 30.0,
        client: httpx.AsyncClient | None = None,
    ) -> None:
        from app.http_client import get_http_client, http_timeout

        self.api_key = api_key
        self.base_url = base_url.rstrip("/")
        self._headers = {
            "X-Reseller-Key": api_key,
            "Accept": "application/json",
            "Content-Type": "application/json",
        }
        # Prefer shared client (connect 5s / read 20s); private client only if injected
        self._owns_client = client is not None
        if client is not None:
            self._client = client
        else:
            self._client = get_http_client()
        self._timeout = http_timeout() if timeout == 30.0 else timeout

    async def aclose(self) -> None:
        # Shared client is closed on bot shutdown; only close owned clients
        if self._owns_client:
            await self._client.aclose()

    async def __aenter__(self) -> "StoreBatClient":
        return self

    async def __aexit__(self, *args: object) -> None:
        await self.aclose()

    async def _request(
        self,
        method: str,
        path: str,
        *,
        json: dict[str, Any] | None = None,
        retries: int = 3,
    ) -> dict[str, Any]:
        last_exc: Exception | None = None
        for attempt in range(retries):
            try:
                url = path if path.startswith("http") else f"{self.base_url}{path}"
                response = await self._client.request(
                    method,
                    url,
                    json=json,
                    headers=self._headers,
                    timeout=self._timeout,
                )
                if response.status_code == 429:
                    wait = float(response.headers.get("Retry-After", "2"))
                    await asyncio.sleep(max(wait, 1.0))
                    continue
                data: Any
                try:
                    data = response.json()
                except Exception:
                    data = {"raw": response.text}

                if response.status_code >= 400:
                    message = ""
                    if isinstance(data, dict):
                        message = str(
                            data.get("error")
                            or data.get("message")
                            or data.get("detail")
                            or response.text
                        )
                    lower = message.lower()
                    if response.status_code in (402, 403) or "balance" in lower or "insufficient" in lower:
                        raise StoreBatLowBalanceError(
                            message or "Insufficient StoreBat balance",
                            status=response.status_code,
                            payload=data,
                        )
                    raise StoreBatError(
                        message or f"HTTP {response.status_code}",
                        status=response.status_code,
                        payload=data,
                    )
                if not isinstance(data, dict):
                    return {"data": data}
                return data
            except (httpx.TimeoutException, httpx.TransportError) as exc:
                last_exc = exc
                await asyncio.sleep(1.0 * (attempt + 1))
        raise StoreBatError(f"Request failed after retries: {last_exc}")

    async def list_products(self) -> list[StoreBatProduct]:
        data = await self._request("GET", "/products")
        try:
            items = data.get("products") or data.get("data") or data.get("items") or []
            if isinstance(data, dict) and not items and "id" in data:
                items = [data]
            if not isinstance(items, list):
                raise TypeError(
                    f"products list expected, got {type(items).__name__}"
                )
        except Exception as exc:
            _log_parse_error("list_products", data)
            raise StoreBatError(
                f"Failed to parse StoreBat products list: {exc}",
                payload=data,
            ) from exc
        return [normalize_product(item) for item in items if isinstance(item, dict)]

    async def quote(self, product_id: int, quantity: int) -> StoreBatQuote:
        data = await self._request(
            "POST",
            "/quote",
            json={"product_id": product_id, "quantity": quantity},
        )
        return parse_quote(data, product_id=product_id, quantity=quantity)

    async def create_order(
        self,
        product_id: int,
        quantity: int,
        idempotency_key: str,
    ) -> StoreBatOrder:
        data = await self._request(
            "POST",
            "/orders",
            json={
                "product_id": product_id,
                "quantity": quantity,
                "idempotency_key": idempotency_key,
            },
        )
        return parse_order(data)

    async def get_order(self, remote_order_id: str) -> StoreBatOrder:
        data = await self._request("GET", f"/orders/{remote_order_id}")
        return parse_order(data, fallback_order_id=remote_order_id)

    async def wait_until_delivered(
        self,
        remote_order_id: str,
        *,
        timeout: float = 120.0,
        interval: float = 2.0,
    ) -> StoreBatOrder:
        deadline = asyncio.get_event_loop().time() + timeout
        last: Optional[StoreBatOrder] = None
        while asyncio.get_event_loop().time() < deadline:
            last = await self.get_order(remote_order_id)
            status = last.status.lower()
            if status in {"delivered", "completed", "success", "done"}:
                return last
            if status in {"failed", "cancelled", "refunded", "rejected"}:
                raise StoreBatError(
                    f"Order {remote_order_id} ended with status={last.status}",
                    payload=last.raw,
                )
            if last.delivery:
                return last
            await asyncio.sleep(interval)
        raise StoreBatError(
            f"Timed out waiting for order {remote_order_id}",
            payload=last.raw if last else None,
        )
