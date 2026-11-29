from __future__ import annotations

from dataclasses import dataclass

from aiogram.types import Document, Message, PhotoSize

from app.config import get_settings

_ALLOWED_MIME = {
    "application/pdf",
    "image/jpeg",
    "image/jpg",
    "image/png",
}
_ALLOWED_EXT = {".pdf", ".jpg", ".jpeg", ".png"}


@dataclass
class ReceiptCheck:
    ok: bool
    reason: str = ""
    kind: str = ""  # photo|document


def validate_receipt_message(message: Message) -> ReceiptCheck:
    cfg = get_settings()
    max_bytes = int(cfg.receipt_max_mb * 1024 * 1024)

    if message.sticker or message.voice or message.video or message.video_note or message.animation:
        return ReceiptCheck(ok=False, reason="نوع الملف غير مدعوم. أرسل PDF أو صورة JPG/PNG.")

    if message.media_group_id:
        return ReceiptCheck(
            ok=False,
            reason="أرسل ملفاً واحداً فقط (بدون ألبوم). يُقبل PDF أو JPG/PNG.",
        )

    if message.photo:
        photo: PhotoSize = message.photo[-1]
        # Telegram photos don't always expose file_size on all sizes
        if photo.file_size and photo.file_size > max_bytes:
            return ReceiptCheck(ok=False, reason=f"الملف أكبر من {cfg.receipt_max_mb:.0f}MB")
        return ReceiptCheck(ok=True, kind="photo")

    if message.document:
        doc: Document = message.document
        mime = (doc.mime_type or "").lower()
        name = (doc.file_name or "").lower()
        if name.endswith((".zip", ".rar", ".7z")) or "zip" in mime or "compressed" in mime:
            return ReceiptCheck(ok=False, reason="يُقبل فقط PDF أو JPG/PNG.")
        ext_ok = any(name.endswith(e) for e in _ALLOWED_EXT)
        mime_ok = mime in _ALLOWED_MIME
        if mime.startswith("image/") and not any(
            name.endswith(e) for e in (".jpg", ".jpeg", ".png")
        ):
            # image/webp etc — reject unless jpeg/png ext
            if not ext_ok:
                return ReceiptCheck(ok=False, reason="يُقبل فقط PDF أو JPG/PNG.")
        if not (mime_ok or ext_ok):
            return ReceiptCheck(ok=False, reason="يُقبل فقط PDF أو JPG/PNG.")
        if doc.file_size and doc.file_size > max_bytes:
            return ReceiptCheck(ok=False, reason=f"الملف أكبر من {cfg.receipt_max_mb:.0f}MB")
        return ReceiptCheck(ok=True, kind="document")

    return ReceiptCheck(ok=False, reason="أرسل إيصال PDF أو صورة.")
