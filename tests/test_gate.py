from __future__ import annotations

from datetime import datetime, timedelta
from unittest.mock import AsyncMock, MagicMock

import pytest
from sqlalchemy.ext.asyncio import AsyncSession

from app.config import get_settings
from app.models import User
from app.services.channel_gate import (
    GateCheckResult,
    check_membership,
    clear_gate_cache,
    is_member_status,
)
from app.services.users import upsert_user


@pytest.fixture(autouse=True)
def _clear_cache():
    clear_gate_cache()
    yield
    clear_gate_cache()


def test_member_statuses() -> None:
    assert is_member_status("member")
    assert is_member_status("administrator")
    assert is_member_status("creator")
    assert is_member_status("restricted", is_member_flag=True)
    assert not is_member_status("restricted", is_member_flag=False)
    assert not is_member_status("left")
    assert not is_member_status("kicked")


@pytest.mark.asyncio
async def test_gate_disabled_passes(session: AsyncSession, monkeypatch) -> None:
    monkeypatch.setenv("REQUIRED_CHANNEL_ID", "")
    get_settings.cache_clear()
    user, _ = await upsert_user(session, telegram_id=10, username="u")
    bot = AsyncMock()
    r = await check_membership(bot, session, user)
    assert r.ok is True
    assert r.reason == "gate_disabled"
    bot.get_chat_member.assert_not_called()
    get_settings.cache_clear()


@pytest.mark.asyncio
async def test_gate_member_ok_and_left(session: AsyncSession, monkeypatch) -> None:
    monkeypatch.setenv("REQUIRED_CHANNEL_ID", "-1001")
    get_settings.cache_clear()
    clear_gate_cache()
    user, _ = await upsert_user(session, telegram_id=11, username="u")
    user.language = "ar"
    await session.flush()

    bot = AsyncMock()
    member = MagicMock()
    member.status = "member"
    bot.get_chat_member = AsyncMock(return_value=member)
    r = await check_membership(bot, session, user, force=True)
    assert r.ok is True
    assert user.channel_verified_at is not None

    clear_gate_cache(11)
    member.status = "left"
    r2 = await check_membership(bot, session, user, force=True)
    assert r2.ok is False
    get_settings.cache_clear()


@pytest.mark.asyncio
async def test_gate_api_error_grace(session: AsyncSession, monkeypatch) -> None:
    monkeypatch.setenv("REQUIRED_CHANNEL_ID", "-1001")
    get_settings.cache_clear()
    clear_gate_cache()
    user, _ = await upsert_user(session, telegram_id=12)
    user.language = "ar"
    user.channel_verified_at = datetime.utcnow() - timedelta(hours=2)
    await session.flush()
    bot = AsyncMock()
    bot.get_chat_member = AsyncMock(side_effect=RuntimeError("telegram down"))
    r = await check_membership(bot, session, user, force=True)
    assert r.ok is True and r.used_grace is True

    clear_gate_cache(12)
    user2, _ = await upsert_user(session, telegram_id=13)
    user2.language = "ar"
    await session.flush()
    r2 = await check_membership(bot, session, user2, force=True)
    assert r2.ok is False and r2.api_error is True
    get_settings.cache_clear()


@pytest.mark.asyncio
async def test_deep_link_payload_survives(session: AsyncSession) -> None:
    user, created = await upsert_user(session, telegram_id=99, username="new")
    assert created
    user.pending_start_payload = "buy_42"
    user.language = None
    await session.flush()
    again = await session.get(User, 99)
    assert again.pending_start_payload == "buy_42"
    assert again.language is None


@pytest.mark.asyncio
async def test_language_then_gate_flow_fields(session: AsyncSession) -> None:
    user, _ = await upsert_user(session, telegram_id=77)
    assert user.language is None  # new user must pick language
    user.language = "ar"
    await session.flush()
    assert user.channel_verified_at is None
