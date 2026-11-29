from __future__ import annotations

import html


def h(value: object) -> str:
    """Escape user/admin-controlled text for parse_mode=HTML."""
    if value is None:
        return ""
    return html.escape(str(value), quote=True)
