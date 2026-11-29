from __future__ import annotations

import math
import re
from decimal import Decimal, InvalidOperation

from app.money import D, money2, money6

_ARABIC_DIGITS = str.maketrans("٠١٢٣٤٥٦٧٨٩۰۱۲۳۴۵۶۷۸۹", "01234567890123456789")
_ZW_RE = re.compile(r"[\u200b-\u200f\u202a-\u202e\u2066-\u2069\ufeff]")


def strip_controls(text: str) -> str:
    return _ZW_RE.sub("", text or "")


def normalize_digits(text: str) -> str:
    s = strip_controls(str(text or "")).translate(_ARABIC_DIGITS)
    s = s.replace("٫", ".").replace("٬", "").replace(",", ".")
    # keep only one decimal point
    if s.count(".") > 1:
        parts = s.split(".")
        s = parts[0] + "." + "".join(parts[1:])
    return s.strip()


def parse_decimal(text: str, *, places: int = 2) -> Decimal:
    s = normalize_digits(text)
    if not s or s in {".", "-", "+"}:
        raise ValueError("empty")
    try:
        val = D(s)
    except (InvalidOperation, ValueError) as exc:
        raise ValueError("invalid number") from exc
    if not val.is_finite():
        raise ValueError("non-finite")
    if places == 6:
        return money6(val)
    return money2(val)


def parse_qty(text: str | int, *, stock: int, max_qty: int = 50) -> int:
    if isinstance(text, int):
        n = text
    else:
        s = normalize_digits(str(text))
        if not s.isdigit() and not (s.startswith("-") and s[1:].isdigit()):
            # allow "3.0"
            try:
                n = int(D(s))
            except Exception as exc:
                raise ValueError("invalid qty") from exc
        else:
            n = int(s)
    if n < 1 or not math.isfinite(float(n)):
        raise ValueError("qty < 1")
    cap = max(1, min(stock if stock > 0 else max_qty, max_qty))
    return max(1, min(n, cap))


def normalize_txid(ref: str) -> str:
    s = strip_controls(ref).strip().lower()
    return s


def normalize_binance_ref(ref: str) -> str:
    return strip_controls(ref).strip()
