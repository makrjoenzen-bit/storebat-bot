from __future__ import annotations

from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from pathlib import Path

from sqlalchemy import event, text
from sqlalchemy.ext.asyncio import (
    AsyncSession,
    async_sessionmaker,
    create_async_engine,
)

from app.config import get_settings
from app.models import Base


def _ensure_sqlite_dir(url: str) -> None:
    if "sqlite" not in url:
        return
    path_part = url.split("sqlite+aiosqlite:///", 1)[-1]
    if path_part.startswith("/"):
        db_path = Path(path_part)
    else:
        db_path = Path(path_part)
    if db_path.parent and str(db_path.parent) not in (".", ""):
        db_path.parent.mkdir(parents=True, exist_ok=True)


settings = get_settings()
_ensure_sqlite_dir(settings.database_url)

engine = create_async_engine(
    settings.database_url,
    echo=False,
    connect_args={"check_same_thread": False},
)


@event.listens_for(engine.sync_engine, "connect")
def _sqlite_on_connect(dbapi_conn, _connection_record) -> None:  # noqa: ANN001
    cursor = dbapi_conn.cursor()
    cursor.execute("PRAGMA journal_mode=WAL")
    cursor.execute("PRAGMA busy_timeout=5000")
    cursor.execute("PRAGMA foreign_keys=ON")
    cursor.close()


SessionLocal = async_sessionmaker(engine, expire_on_commit=False, class_=AsyncSession)


# Lightweight additive migrations (SQLite): ADD COLUMN if missing.
_PENDING_COLUMNS: dict[str, list[tuple[str, str]]] = {
    "products": [
        ("supplier_name", "TEXT"),
        ("category", "VARCHAR(128)"),
        ("low_stock_threshold", "INTEGER DEFAULT 3"),
        ("low_stock_alerted", "BOOLEAN DEFAULT 0"),
        ("channel_message_id", "INTEGER"),
        ("channel_card_state", "VARCHAR(32)"),
    ],
    "users": [
        ("username", "VARCHAR(64)"),
        ("first_name", "VARCHAR(128)"),
        ("last_name", "VARCHAR(128)"),
        ("language", "VARCHAR(8)"),
        ("channel_verified_at", "DATETIME"),
        ("pending_start_payload", "VARCHAR(255)"),
        ("referred_by", "INTEGER"),
        ("is_banned", "BOOLEAN DEFAULT 0"),
        ("last_seen_at", "DATETIME"),
    ],
    "orders": [
        ("reminded_30", "BOOLEAN DEFAULT 0"),
        ("reminded_50", "BOOLEAN DEFAULT 0"),
        ("expiry_notified", "BOOLEAN DEFAULT 0"),
        ("expected_pay_amount", "FLOAT"),
        ("receipt_file_unique_id", "VARCHAR(255)"),
        ("receipt_sha256", "VARCHAR(64)"),
        ("receipt_txn_number", "VARCHAR(64)"),
        ("last_error", "TEXT"),
        ("fulfillment_alerted", "BOOLEAN DEFAULT 0"),
        ("margin_alerted", "BOOLEAN DEFAULT 0"),
        ("cost_at_purchase", "FLOAT"),
        ("delivered_qty", "INTEGER DEFAULT 0"),
    ],
    "coupons": [
        ("per_user_limit", "INTEGER DEFAULT 1"),
        ("min_order", "FLOAT DEFAULT 0"),
        ("expires_at", "DATETIME"),
    ],
}


async def _migrate_add_columns(conn) -> None:  # noqa: ANN001
    for table, cols in _PENDING_COLUMNS.items():
        existing = {
            row[1]
            for row in (
                await conn.execute(text(f"PRAGMA table_info({table})"))
            ).fetchall()
        }
        for name, ddl in cols:
            if name in existing:
                continue
            await conn.execute(text(f"ALTER TABLE {table} ADD COLUMN {name} {ddl}"))


_INDEXES = [
    "CREATE INDEX IF NOT EXISTS ix_orders_status_created ON orders(status, created_at)",
    "CREATE INDEX IF NOT EXISTS ix_orders_user_id ON orders(user_id)",
    "CREATE INDEX IF NOT EXISTS ix_orders_payment_ref ON orders(payment_ref)",
    "CREATE INDEX IF NOT EXISTS ix_product_subs_product ON product_subscriptions(product_id)",
    "CREATE INDEX IF NOT EXISTS ix_users_referred_by ON users(referred_by)",
]


async def init_db() -> None:
    _ensure_sqlite_dir(settings.database_url)
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)
        if "sqlite" in settings.database_url:
            await conn.execute(text("PRAGMA journal_mode=WAL"))
            await _migrate_add_columns(conn)
            for stmt in _INDEXES:
                await conn.execute(text(stmt))


@asynccontextmanager
async def session_scope() -> AsyncIterator[AsyncSession]:
    session = SessionLocal()
    try:
        yield session
        await session.commit()
    except Exception:
        await session.rollback()
        raise
    finally:
        await session.close()


async def begin_immediate(session: AsyncSession) -> None:
    """Upgrade the current SQLite txn to IMMEDIATE for atomic stock pops."""
    bind = session.get_bind()
    if bind is not None and bind.dialect.name == "sqlite":
        await session.execute(text("BEGIN IMMEDIATE"))
