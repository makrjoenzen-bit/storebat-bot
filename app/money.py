from __future__ import annotations

from decimal import Decimal, ROUND_HALF_UP
from typing import Any

TWOPLACES = Decimal("0.01")
SIXPLACES = Decimal("0.000001")


def D(value: Any, default: str = "0") -> Decimal:
    """Coerce any numeric-ish value to Decimal (never via binary float)."""
    if value is None:
        return Decimal(default)
    if isinstance(value, Decimal):
        return value
    if isinstance(value, int):
        return Decimal(value)
    if isinstance(value, float):
        # Convert via str to avoid binary float artifacts at call sites that
        # still pass legacy floats from ORM/SQLite.
        return Decimal(str(value))
    return Decimal(str(value).strip() or default)


def money2(value: Any) -> Decimal:
    return D(value).quantize(TWOPLACES, rounding=ROUND_HALF_UP)


def money6(value: Any) -> Decimal:
    return D(value).quantize(SIXPLACES, rounding=ROUND_HALF_UP)


def money(amount: Any) -> str:
    return f"${money2(amount)}"


def dec_str(amount: Any, places: int = 6) -> str:
    q = Decimal(10) ** -places
    return str(D(amount).quantize(q, rounding=ROUND_HALF_UP))
