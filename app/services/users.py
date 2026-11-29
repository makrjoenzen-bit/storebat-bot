from __future__ import annotations

import json
from datetime import datetime, timezone
from typing import Any, Optional

from sqlalchemy import or_, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.models import User, UserEvent


def utcnow() -> datetime:
    return datetime.now(timezone.utc).replace(tzinfo=None)


def display_name(user: User) -> str:
    parts = [p for p in (user.first_name, user.last_name) if p]
    return " ".join(parts) if parts else "—"


def customer_block_html(user: User | None, *, user_id: int | None = None, order_id: int | None = None) -> str:
    """Admin-facing customer identity block (never for channels)."""
    from app.security.html_safe import h

    uid = user.telegram_id if user else user_id
    name = h(display_name(user) if user else "—")
    uname = f"@{h(user.username)}" if user and user.username else "—"
    lines = [
        "👤 <b>الزبون</b>",
        f"الاسم: {name}",
        f"المعرف: {uname}",
        f"ID: <code>{h(uid)}</code>",
    ]
    if uid:
        lines.append(f'<a href="tg://user?id={int(uid)}">فتح المحادثة</a>')
    if order_id is not None:
        lines.append(f"الطلب: <b>#{int(order_id)}</b>")
    return "\n".join(lines)


async def upsert_user(
    session: AsyncSession,
    *,
    telegram_id: int,
    username: str | None = None,
    first_name: str | None = None,
    last_name: str | None = None,
) -> tuple[User, bool]:
    """Upsert user. Returns (user, created)."""
    user = await session.get(User, telegram_id)
    created = False
    if user is None:
        user = User(
            telegram_id=telegram_id,
            username=username,
            first_name=first_name,
            last_name=last_name,
            language=None,
            last_seen_at=utcnow(),
        )
        session.add(user)
        created = True
    else:
        if username is not None and user.username != username:
            user.username = username
        if first_name is not None and user.first_name != first_name:
            user.first_name = first_name
        if last_name is not None and user.last_name != last_name:
            user.last_name = last_name
        user.last_seen_at = utcnow()
    await session.flush()
    return user, created


async def log_event(
    session: AsyncSession,
    user_id: int,
    event: str,
    meta: dict[str, Any] | str | None = None,
) -> None:
    if isinstance(meta, dict):
        meta_s = json.dumps(meta, ensure_ascii=False)[:2000]
    else:
        meta_s = (meta or "")[:2000]
    session.add(UserEvent(user_id=user_id, event=event, meta=meta_s))
    await session.flush()


async def search_users(session: AsyncSession, query: str, limit: int = 20) -> list[User]:
    q = (query or "").strip().lstrip("@")
    if not q:
        return []
    if q.isdigit():
        user = await session.get(User, int(q))
        return [user] if user else []
    result = await session.execute(
        select(User)
        .where(
            or_(
                User.username.ilike(f"%{q}%"),
                User.first_name.ilike(f"%{q}%"),
                User.last_name.ilike(f"%{q}%"),
            )
        )
        .order_by(User.last_seen_at.desc())
        .limit(limit)
    )
    return list(result.scalars().all())


async def get_user(session: AsyncSession, telegram_id: int) -> Optional[User]:
    return await session.get(User, telegram_id)
