from __future__ import annotations


def mask_ref(value: str | None) -> str:
    """Keep first 4 + last 3 (or first 2 + last 2 if shorter)."""
    if not value:
        return "—"
    s = str(value).strip()
    if len(s) <= 4:
        return "***"
    if len(s) < 10:
        return f"{s[:2]}***{s[-2:]}"
    return f"{s[:4]}***{s[-3:]}"
