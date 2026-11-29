from __future__ import annotations

import hashlib
import re
from dataclasses import dataclass
from typing import Optional

from sqlalchemy import or_, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.models import Order

# Sham Cash / common transfer refs in Arabic receipts
_TXN_RE = re.compile(
    r"(?:رقم\s*العملية|رقم\s*العملية\s*:|Txn|TXN|Ref|Reference|Operation)\s*[:#]?\s*([A-Za-z0-9\-]{6,64})",
    re.IGNORECASE,
)
_DIGITS_RE = re.compile(r"\b(\d{8,20})\b")


@dataclass
class ReceiptFingerprint:
    file_id: str
    file_unique_id: Optional[str]
    sha256: Optional[str]
    txn_number: Optional[str]
    receipt_type: str  # photo | document


class DuplicateReceiptError(Exception):
    def __init__(self, existing_order_id: int):
        self.existing_order_id = existing_order_id
        super().__init__(f"Duplicate receipt used on order #{existing_order_id}")


def sha256_bytes(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def extract_txn_number(*texts: str | None) -> Optional[str]:
    blob = " ".join(t for t in texts if t)
    if not blob:
        return None
    m = _TXN_RE.search(blob)
    if m:
        return m.group(1).strip()
    # Fallback: longest digit run (common on Sham Cash slips)
    nums = _DIGITS_RE.findall(blob)
    if nums:
        return max(nums, key=len)
    return None


def extract_txn_from_pdf(data: bytes) -> Optional[str]:
    """Optional pypdf text extraction — soft dependency."""
    try:
        from io import BytesIO

        from pypdf import PdfReader

        reader = PdfReader(BytesIO(data))
        parts: list[str] = []
        for page in reader.pages[:5]:
            try:
                parts.append(page.extract_text() or "")
            except Exception:
                continue
        return extract_txn_number("\n".join(parts))
    except ImportError:
        return None
    except Exception:
        return None


async def find_duplicate_receipt(
    session: AsyncSession,
    *,
    file_unique_id: Optional[str],
    sha256: Optional[str],
    txn_number: Optional[str],
    exclude_order_id: Optional[int] = None,
) -> Optional[Order]:
    clauses = []
    if file_unique_id:
        clauses.append(Order.receipt_file_unique_id == file_unique_id)
    if sha256:
        clauses.append(Order.receipt_sha256 == sha256)
    if txn_number:
        clauses.append(Order.receipt_txn_number == txn_number)
    if not clauses:
        return None
    stmt = select(Order).where(or_(*clauses))
    if exclude_order_id is not None:
        stmt = stmt.where(Order.id != exclude_order_id)
    result = await session.execute(stmt.limit(1))
    return result.scalar_one_or_none()


async def assert_receipt_unique(
    session: AsyncSession,
    fp: ReceiptFingerprint,
    *,
    exclude_order_id: Optional[int] = None,
) -> None:
    existing = await find_duplicate_receipt(
        session,
        file_unique_id=fp.file_unique_id,
        sha256=fp.sha256,
        txn_number=fp.txn_number,
        exclude_order_id=exclude_order_id,
    )
    if existing is not None:
        raise DuplicateReceiptError(existing.id)
