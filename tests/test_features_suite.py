from __future__ import annotations

import uuid
from datetime import datetime, timedelta
from unittest.mock import AsyncMock, MagicMock

import pytest
from sqlalchemy.ext.asyncio import AsyncSession

from app.config import get_settings
from app.models import (
    DeliveryType,
    Order,
    OrderStatus,
    PaymentMethod,
    Product,
    ProductSource,
    ProductSubscription,
    ReferralCampaign,
    ReferralReward,
    User,
)
from app.services.masking import mask_ref
from app.services.notify_stock import notify_subscribers, subscribe_product
from app.services.referrals import (
    ReferralError,
    attribute_referral,
    count_invites,
    grant_reward,
    maybe_open_reward,
    on_invitee_qualified,
)
from app.services.trust_channel import proof_card_html, proof_leak_scan
from app.services.users import customer_block_html, upsert_user


def test_mask_ref() -> None:
    assert mask_ref("ABCDEFGHIJK") == "ABCD***IJK"
    assert "***" in mask_ref("short")
    assert mask_ref("") == "—"


@pytest.mark.asyncio
async def test_users_upsert_updates_username(session: AsyncSession) -> None:
    u, created = await upsert_user(session, telegram_id=1, username="a", first_name="A")
    assert created
    u2, created2 = await upsert_user(session, telegram_id=1, username="b", first_name="B")
    assert created2 is False
    assert u2.username == "b" and u2.first_name == "B"


def test_customer_block_has_link() -> None:
    u = User(telegram_id=99, username="bob", first_name="Bob")
    html = customer_block_html(u, order_id=5)
    assert "99" in html and "tg://user?id=99" in html and "#5" in html and "@bob" in html


@pytest.mark.asyncio
async def test_referral_rules(session: AsyncSession) -> None:
    ref, _ = await upsert_user(session, telegram_id=100, username="ref")
    ref.language = "ar"
    invitee, created = await upsert_user(session, telegram_id=101, username="new")
    assert created
    with pytest.raises(ReferralError):
        await attribute_referral(session, invitee=invitee, referrer_id=101)
    ok = await attribute_referral(session, invitee=invitee, referrer_id=100)
    assert ok and invitee.referred_by == 100
    # immutable
    invitee2, _ = await upsert_user(session, telegram_id=101)
    invitee2.referred_by = 100
    ok2 = await attribute_referral(session, invitee=invitee2, referrer_id=100)
    assert ok2 is False
    # existing user cannot be attributed as new — simulate non-created
    old, created_old = await upsert_user(session, telegram_id=102)
    assert created_old
    # second upsert is not new; attribution should only be called when created


@pytest.mark.asyncio
async def test_referral_qualify_first_purchase(session: AsyncSession, monkeypatch) -> None:
    monkeypatch.setenv("REFERRAL_QUALIFY_MODE", "first_purchase")
    get_settings.cache_clear()
    ref, _ = await upsert_user(session, telegram_id=200)
    inv, _ = await upsert_user(session, telegram_id=201)
    inv.referred_by = 200
    await session.flush()
    stats = await count_invites(session, 200)
    assert stats["qualified"] == 0 and stats["pending"] == 1
    p = Product(
        name="P",
        price=1,
        source=ProductSource.CUSTOM,
        delivery_type=DeliveryType.MANUAL,
        visible=True,
    )
    session.add(p)
    await session.flush()
    session.add(
        Order(
            user_id=201,
            product_id=p.id,
            quantity=1,
            unit_price=5,
            total=5,  # >= REFERRAL_MIN_ORDER_USD (default 2.00)
            status=OrderStatus.DELIVERED,
            idempotency_key=str(uuid.uuid4()),
        )
    )
    await session.flush()
    stats2 = await count_invites(session, 200)
    assert stats2["qualified"] == 1
    get_settings.cache_clear()


@pytest.mark.asyncio
async def test_referral_qualify_channel_join(session: AsyncSession, monkeypatch) -> None:
    monkeypatch.setenv("REFERRAL_QUALIFY_MODE", "channel_join")
    get_settings.cache_clear()
    ref, _ = await upsert_user(session, telegram_id=210)
    inv, _ = await upsert_user(session, telegram_id=211)
    inv.referred_by = 210
    inv.channel_verified_at = datetime.utcnow()
    await session.flush()
    stats = await count_invites(session, 210)
    assert stats["qualified"] == 1
    get_settings.cache_clear()


@pytest.mark.asyncio
async def test_reward_once_and_grant_idempotent(session: AsyncSession) -> None:
    ref, _ = await upsert_user(session, telegram_id=300)
    camp = ReferralCampaign(name="C", threshold=1, reward_text="FREE", active=True, max_times_per_user=1)
    session.add(camp)
    await session.flush()
    opened = await maybe_open_reward(session, ref, qualified=1)
    assert len(opened) == 1
    opened2 = await maybe_open_reward(session, ref, qualified=1)
    assert opened2 == []
    reward = opened[0]
    assert await grant_reward(session, reward, credentials=["x:y"]) is True
    assert await grant_reward(session, reward, credentials=["x:y"]) is False
    assert reward.status == "granted"


@pytest.mark.asyncio
async def test_banned_referrer_not_counted(session: AsyncSession) -> None:
    ref, _ = await upsert_user(session, telegram_id=400)
    ref.is_banned = True
    inv, _ = await upsert_user(session, telegram_id=401)
    ok = await attribute_referral(session, invitee=inv, referrer_id=400)
    assert ok is False


@pytest.mark.asyncio
async def test_notify_double_subscribe_and_trigger(session: AsyncSession) -> None:
    p = Product(
        name="N",
        price=1,
        source=ProductSource.CUSTOM,
        delivery_type=DeliveryType.STOCK,
        visible=True,
        stock=0,
    )
    session.add(p)
    await session.flush()
    assert await subscribe_product(session, 1, p.id) is True
    assert await subscribe_product(session, 1, p.id) is False
    bot = AsyncMock()
    bot.send_message = AsyncMock(return_value=MagicMock())
    # blocked user
    bot.send_message.side_effect = [Exception("Forbidden: bot was blocked by the user")]
    await subscribe_product(session, 2, p.id)
    # reset side effect after first
    async def _send(uid, *a, **k):
        if uid == 2:
            raise Exception("Forbidden: bot was blocked by the user")
        return MagicMock()

    bot.send_message = AsyncMock(side_effect=_send)
    # re-activate both
    for uid in (1, 2):
        await subscribe_product(session, uid, p.id)
    result = await notify_subscribers(bot, session, p, throttle_s=0)
    assert result["sent"] == 1
    assert result["skipped"] == 1
    # second notify should send 0 (already notified)
    result2 = await notify_subscribers(bot, session, p, throttle_s=0)
    assert result2["sent"] == 0


def test_proof_card_leak_scan() -> None:
    p = Product(
        id=1,
        name="Prod",
        price=5,
        supplier_name="SECRET-SUPPLIER",
        source=ProductSource.CUSTOM,
        delivery_type=DeliveryType.STOCK,
    )
    order = Order(
        id=9,
        user_id=12345,
        username="leakyuser",
        product_id=1,
        quantity=2,
        unit_price=5,
        total=10,
        payment_method=PaymentMethod.SHAM_CASH,
        payment_ref="ABCDEF1234567890",
        receipt_txn_number="TXN99887766",
        delivery_payload="enc:secretcreds",
    )
    order.product = p
    html = proof_card_html(order)
    assert "تمت العملية بنجاح" in html
    assert "شام كاش" in html
    hits = proof_leak_scan(
        html,
        forbidden=[
            "leakyuser",
            "12345",
            "SECRET-SUPPLIER",
            "secretcreds",
            "ABCDEF1234567890",
            "TXN99887766",
        ],
    )
    assert hits == []
    # masked bits present
    assert "***" in html


@pytest.mark.asyncio
async def test_proof_no_double_post(session: AsyncSession) -> None:
    from app.services.trust_channel import publish_proof

    p = Product(
        name="P",
        price=1,
        source=ProductSource.CUSTOM,
        delivery_type=DeliveryType.MANUAL,
        visible=True,
    )
    session.add(p)
    await session.flush()
    order = Order(
        user_id=1,
        product_id=p.id,
        quantity=1,
        unit_price=1,
        total=1,
        status=OrderStatus.DELIVERED,
        payment_method=PaymentMethod.BINANCE,
        payment_ref="REF123456789",
        idempotency_key=str(uuid.uuid4()),
        trust_posted=False,
    )
    session.add(order)
    await session.flush()
    order.product = p

    class FakeBot:
        def __init__(self) -> None:
            self.sent = 0

        async def send_message(self, *a, **k):
            self.sent += 1

            class M:
                message_id = 7

            return M()

    bot = FakeBot()
    # need trust channel
    from app.models import SETTING_TRUST_CHANNEL_ID
    from app.services.settings_svc import set_setting

    await set_setting(session, SETTING_TRUST_CHANNEL_ID, "-100")
    r1 = await publish_proof(bot, session, order)  # type: ignore[arg-type]
    r2 = await publish_proof(bot, session, order)  # type: ignore[arg-type]
    assert r1 == 7 and r2 is None and bot.sent == 1
