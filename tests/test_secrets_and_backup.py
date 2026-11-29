"""Log-capture (no secrets) + backup/corrupt/restore + FERNET decrypt."""
from __future__ import annotations

import logging
import os
import uuid
from pathlib import Path

import pytest
from sqlalchemy import event
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine

os.environ.setdefault("BOT_TOKEN", "000000:TEST_TOKEN")
os.environ.setdefault("ADMIN_IDS", "1")
os.environ.setdefault("FERNET_KEY", "test-fernet-secret-for-unit-tests")
os.environ.setdefault("STOREBAT_API_KEY", "test-key")

from app.config import get_settings
from app.logging_setup import SecretMaskFilter, register_secret_values, setup_logging
from app.models import Base, DeliveryType, Order, OrderStatus, Product, ProductSource
from app.services import crypto_box
from app.services.backup import create_backup, restore_backup
from app.services.crypto_box import decrypt_text, encrypt_text
from app.storebat import StoreBatClient


def test_log_capture_never_leaks_secrets(tmp_path: Path, monkeypatch) -> None:
    import io

    bot_token = "1234567890:AAHdqTcvCH1vGWJxfSeofSAs0K5PALDsaw"
    api_key = "sk_live_storebat_SECRET_value_do_not_log"
    fernet = "dGVzdC1mZXJuZXQta2V5LWZvci1sb2ctY2FwdHVyZSEh"

    monkeypatch.setenv("BOT_TOKEN", bot_token)
    monkeypatch.setenv("STOREBAT_API_KEY", api_key)
    monkeypatch.setenv("FERNET_KEY", fernet)
    get_settings.cache_clear()
    crypto_box.get_fernet.cache_clear()

    setup_logging(log_dir=str(tmp_path / "logs"))
    register_secret_values(bot_token, api_key, fernet)

    buf = io.StringIO()
    capture = logging.StreamHandler(buf)
    capture.setLevel(logging.DEBUG)
    capture.addFilter(SecretMaskFilter())
    capture.setFormatter(logging.Formatter("%(levelname)s %(name)s: %(message)s"))
    root = logging.getLogger()
    root.addHandler(capture)

    try:
        cfg = get_settings()
        logging.getLogger("store-bot").info(
            "Bot started token=%s admins=%s", cfg.bot_token, cfg.admin_ids
        )
        logging.getLogger("app.storebat").error(
            "API error api_key=%s X-Reseller-Key: %s",
            cfg.storebat_api_key,
            cfg.storebat_api_key,
        )
        logging.getLogger("app.services.crypto_box").warning(
            "fernet_key=%s encrypt probe", cfg.fernet_key
        )
        logging.getLogger("app.handlers.payment").info(
            "payment verify BOT_TOKEN=%s STOREBAT_API_KEY=%s FERNET_KEY=%s",
            bot_token,
            api_key,
            fernet,
        )
        client = StoreBatClient(api_key)
        logging.getLogger("app.storebat").info(
            "client ready base=%s", client.base_url
        )

        text = buf.getvalue()
        log_file = (tmp_path / "logs" / "bot.log").read_text(encoding="utf-8")
        for blob in (text, log_file):
            assert bot_token not in blob
            assert api_key not in blob
            assert fernet not in blob
        assert "***" in text
    finally:
        root.removeHandler(capture)
        get_settings.cache_clear()
        crypto_box.get_fernet.cache_clear()
        monkeypatch.setenv("BOT_TOKEN", "000000:TEST_TOKEN")
        monkeypatch.setenv("STOREBAT_API_KEY", "test-key")
        monkeypatch.setenv("FERNET_KEY", "test-fernet-secret-for-unit-tests")
        get_settings.cache_clear()
        crypto_box.get_fernet.cache_clear()


@pytest.mark.asyncio
async def test_backup_corrupt_restore_same_fernet(tmp_path: Path, monkeypatch) -> None:
    fernet_secret = "backup-restore-fernet-secret-key-xyz"
    monkeypatch.setenv("FERNET_KEY", fernet_secret)
    db_path = tmp_path / "live.db"
    url = f"sqlite+aiosqlite:///{db_path.as_posix()}"
    monkeypatch.setenv("DATABASE_URL", url)
    get_settings.cache_clear()
    crypto_box.get_fernet.cache_clear()

    engine = create_async_engine(url, connect_args={"check_same_thread": False})

    @event.listens_for(engine.sync_engine, "connect")
    def _on_connect(dbapi_conn, _) -> None:  # noqa: ANN001
        cur = dbapi_conn.cursor()
        cur.execute("PRAGMA foreign_keys=ON")
        cur.close()

    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)
    factory = async_sessionmaker(engine, expire_on_commit=False, class_=AsyncSession)

    plain = "user:restored@example.com\npass:KeepMeSecret"
    async with factory() as session:
        p = Product(
            name="BackupProd",
            price=3.0,
            source=ProductSource.CUSTOM,
            delivery_type=DeliveryType.STOCK,
            stock=1,
            visible=True,
        )
        session.add(p)
        await session.flush()
        order = Order(
            user_id=42,
            product_id=p.id,
            quantity=1,
            unit_price=3.0,
            total=3.0,
            status=OrderStatus.DELIVERED,
            delivery_payload=encrypt_text(plain),
            idempotency_key=str(uuid.uuid4()),
        )
        session.add(order)
        await session.commit()
        order_id = order.id
        assert order.delivery_payload.startswith("enc:")

    backup_dir = tmp_path / "backups"
    backup = await create_backup(dest_dir=backup_dir, keep=5)
    assert backup is not None and backup.exists()

    # Corrupt primary DB
    db_path.write_bytes(b"CORRUPTED_SQLITE_GARBAGE")

    # Restore
    restore_backup(backup, db_path)
    assert db_path.stat().st_size > 100

    # Same FERNET_KEY still decrypts
    engine2 = create_async_engine(url, connect_args={"check_same_thread": False})
    factory2 = async_sessionmaker(engine2, expire_on_commit=False, class_=AsyncSession)
    async with factory2() as session:
        order = await session.get(Order, order_id)
        assert order is not None
        assert decrypt_text(order.delivery_payload) == plain

    await engine.dispose()
    await engine2.dispose()
    get_settings.cache_clear()
    crypto_box.get_fernet.cache_clear()
    monkeypatch.setenv("FERNET_KEY", "test-fernet-secret-for-unit-tests")
    monkeypatch.setenv("DATABASE_URL", "sqlite+aiosqlite:///:memory:")
    get_settings.cache_clear()
    crypto_box.get_fernet.cache_clear()
