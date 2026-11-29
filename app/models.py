from __future__ import annotations

import enum
from datetime import datetime
from typing import List, Optional

from sqlalchemy import (
    Boolean,
    DateTime,
    Enum,
    Float,
    ForeignKey,
    Integer,
    String,
    Text,
    UniqueConstraint,
    func,
)
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column, relationship


class Base(DeclarativeBase):
    pass


class ProductSource(str, enum.Enum):
    STOREBAT = "storebat"
    CUSTOM = "custom"


class DeliveryType(str, enum.Enum):
    API = "api"  # StoreBat auto
    STOCK = "stock"  # local ready credentials
    MANUAL = "manual"  # admin pastes credentials


class OrderStatus(str, enum.Enum):
    DRAFT = "draft"
    AWAITING_PAYMENT = "awaiting_payment"
    SHAM_PENDING_REVIEW = "sham_pending_review"
    PAID_AWAITING_FULFILLMENT = "paid_awaiting_fulfillment"
    BUYING = "buying"
    POLLING = "polling"
    AWAITING_MANUAL_DELIVERY = "awaiting_manual_delivery"
    DELIVERED = "delivered"
    REJECTED = "rejected"
    CANCELLED = "cancelled"
    FAILED = "failed"
    FAILED_REFUNDABLE = "failed_refundable"
    EXPIRED = "expired"
    AWAITING_RECEIPT = "awaiting_receipt"


# Statuses that still "hold" an expected_pay_amount reservation
ACTIVE_PAY_STATUSES = (
    OrderStatus.DRAFT,
    OrderStatus.AWAITING_PAYMENT,
    OrderStatus.AWAITING_RECEIPT,
    OrderStatus.SHAM_PENDING_REVIEW,
    OrderStatus.PAID_AWAITING_FULFILLMENT,
    OrderStatus.BUYING,
    OrderStatus.POLLING,
    OrderStatus.AWAITING_MANUAL_DELIVERY,
)

# Never auto-expire these
NON_EXPIRABLE_STATUSES = (
    OrderStatus.SHAM_PENDING_REVIEW,
    OrderStatus.PAID_AWAITING_FULFILLMENT,
    OrderStatus.BUYING,
    OrderStatus.POLLING,
    OrderStatus.AWAITING_MANUAL_DELIVERY,
    OrderStatus.DELIVERED,
    OrderStatus.REJECTED,
    OrderStatus.CANCELLED,
    OrderStatus.FAILED,
    OrderStatus.FAILED_REFUNDABLE,
    OrderStatus.EXPIRED,
)


class PaymentMethod(str, enum.Enum):
    SHAM_CASH = "sham_cash"
    BINANCE = "binance"
    CRYPTO = "crypto"
    SUPPORT = "support"


class Product(Base):
    __tablename__ = "products"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    storebat_id: Mapped[Optional[int]] = mapped_column(Integer, unique=True, nullable=True)
    name: Mapped[str] = mapped_column(String(255), nullable=False)
    description: Mapped[str] = mapped_column(Text, default="")
    price: Mapped[float] = mapped_column(Float, default=0.0)
    warranty: Mapped[str] = mapped_column(String(255), default="")
    stock: Mapped[int] = mapped_column(Integer, default=0)
    source: Mapped[ProductSource] = mapped_column(
        Enum(ProductSource), default=ProductSource.CUSTOM
    )
    delivery_type: Mapped[DeliveryType] = mapped_column(
        Enum(DeliveryType), default=DeliveryType.STOCK
    )
    supplier_name: Mapped[Optional[str]] = mapped_column(String(255), nullable=True)
    category: Mapped[Optional[str]] = mapped_column(String(128), nullable=True, index=True)
    low_stock_threshold: Mapped[int] = mapped_column(Integer, default=3)
    low_stock_alerted: Mapped[bool] = mapped_column(Boolean, default=False)
    channel_message_id: Mapped[Optional[int]] = mapped_column(Integer, nullable=True)
    channel_card_state: Mapped[Optional[str]] = mapped_column(String(32), nullable=True)  # available|soldout
    visible: Mapped[bool] = mapped_column(Boolean, default=True)
    created_at: Mapped[datetime] = mapped_column(DateTime, server_default=func.now())
    updated_at: Mapped[datetime] = mapped_column(
        DateTime, server_default=func.now(), onupdate=func.now()
    )

    stock_items: Mapped[List["StockItem"]] = relationship(
        back_populates="product", cascade="all, delete-orphan"
    )
    bulk_prices: Mapped[List["BulkPrice"]] = relationship(
        back_populates="product", cascade="all, delete-orphan"
    )
    orders: Mapped[List["Order"]] = relationship(back_populates="product")


class StockItem(Base):
    __tablename__ = "stock_items"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    product_id: Mapped[int] = mapped_column(ForeignKey("products.id"), nullable=False)
    content: Mapped[str] = mapped_column(Text, nullable=False)  # Fernet ciphertext
    used: Mapped[bool] = mapped_column(Boolean, default=False)
    order_id: Mapped[Optional[int]] = mapped_column(ForeignKey("orders.id"), nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime, server_default=func.now())

    product: Mapped["Product"] = relationship(back_populates="stock_items")


class BulkPrice(Base):
    __tablename__ = "bulk_prices"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    product_id: Mapped[int] = mapped_column(ForeignKey("products.id"), nullable=False)
    min_qty: Mapped[int] = mapped_column(Integer, nullable=False)
    unit_price: Mapped[float] = mapped_column(Float, nullable=False)

    product: Mapped["Product"] = relationship(back_populates="bulk_prices")


class Coupon(Base):
    __tablename__ = "coupons"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    code: Mapped[str] = mapped_column(String(64), unique=True, nullable=False)
    discount_percent: Mapped[float] = mapped_column(Float, default=0.0)
    discount_fixed: Mapped[float] = mapped_column(Float, default=0.0)
    max_uses: Mapped[int] = mapped_column(Integer, default=0)  # 0 = unlimited
    uses: Mapped[int] = mapped_column(Integer, default=0)
    per_user_limit: Mapped[int] = mapped_column(Integer, default=1)
    min_order: Mapped[float] = mapped_column(Float, default=0.0)
    expires_at: Mapped[Optional[datetime]] = mapped_column(DateTime, nullable=True)
    active: Mapped[bool] = mapped_column(Boolean, default=True)
    created_at: Mapped[datetime] = mapped_column(DateTime, server_default=func.now())


class CouponRedemption(Base):
    __tablename__ = "coupon_redemptions"
    __table_args__ = (UniqueConstraint("coupon_id", "user_id", "order_id", name="uq_coupon_user_order"),)

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    coupon_id: Mapped[int] = mapped_column(ForeignKey("coupons.id"), nullable=False)
    user_id: Mapped[int] = mapped_column(Integer, nullable=False, index=True)
    order_id: Mapped[Optional[int]] = mapped_column(ForeignKey("orders.id"), nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime, server_default=func.now())


class User(Base):
    """Canonical users registry (minimal PII)."""

    __tablename__ = "users"

    telegram_id: Mapped[int] = mapped_column(Integer, primary_key=True)
    username: Mapped[Optional[str]] = mapped_column(String(64), nullable=True)
    first_name: Mapped[Optional[str]] = mapped_column(String(128), nullable=True)
    last_name: Mapped[Optional[str]] = mapped_column(String(128), nullable=True)
    language: Mapped[Optional[str]] = mapped_column(String(8), nullable=True)  # None = not chosen yet
    channel_verified_at: Mapped[Optional[datetime]] = mapped_column(DateTime, nullable=True)
    pending_start_payload: Mapped[Optional[str]] = mapped_column(String(255), nullable=True)
    referred_by: Mapped[Optional[int]] = mapped_column(Integer, nullable=True, index=True)
    is_banned: Mapped[bool] = mapped_column(Boolean, default=False)
    created_at: Mapped[datetime] = mapped_column(DateTime, server_default=func.now())
    last_seen_at: Mapped[datetime] = mapped_column(DateTime, server_default=func.now())

    # Back-compat aliases used by older code paths
    @property
    def user_id(self) -> int:
        return self.telegram_id

    @property
    def lang(self) -> str:
        return self.language or "ar"

    @lang.setter
    def lang(self, value: str) -> None:
        self.language = value

    @property
    def banned(self) -> bool:
        return self.is_banned

    @banned.setter
    def banned(self, value: bool) -> None:
        self.is_banned = value


# Backward-compatible alias
UserProfile = User


class UserEvent(Base):
    __tablename__ = "user_events"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    user_id: Mapped[int] = mapped_column(Integer, nullable=False, index=True)
    event: Mapped[str] = mapped_column(String(64), nullable=False, index=True)
    meta: Mapped[str] = mapped_column(Text, default="")
    created_at: Mapped[datetime] = mapped_column(DateTime, server_default=func.now())


class ReferralCampaign(Base):
    __tablename__ = "referral_campaigns"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    name: Mapped[str] = mapped_column(String(128), nullable=False)
    threshold: Mapped[int] = mapped_column(Integer, default=10)
    reward_product_id: Mapped[Optional[int]] = mapped_column(ForeignKey("products.id"), nullable=True)
    reward_text: Mapped[Optional[str]] = mapped_column(Text, nullable=True)
    max_times_per_user: Mapped[int] = mapped_column(Integer, default=1)
    active: Mapped[bool] = mapped_column(Boolean, default=True)
    created_at: Mapped[datetime] = mapped_column(DateTime, server_default=func.now())


class ReferralReward(Base):
    __tablename__ = "referral_rewards"
    __table_args__ = (
        UniqueConstraint("campaign_id", "user_id", "occurrence", name="uq_referral_reward"),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    campaign_id: Mapped[int] = mapped_column(ForeignKey("referral_campaigns.id"), nullable=False)
    user_id: Mapped[int] = mapped_column(Integer, nullable=False, index=True)
    occurrence: Mapped[int] = mapped_column(Integer, default=1)  # 1st/2nd time hitting threshold
    status: Mapped[str] = mapped_column(String(32), default="pending")  # pending|granted|rejected
    granted_at: Mapped[Optional[datetime]] = mapped_column(DateTime, nullable=True)
    delivery_payload: Mapped[Optional[str]] = mapped_column(Text, nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime, server_default=func.now())


class ProductSubscription(Base):
    __tablename__ = "product_subscriptions"
    __table_args__ = (
        UniqueConstraint("user_id", "product_id", name="uq_product_sub"),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    user_id: Mapped[int] = mapped_column(Integer, nullable=False, index=True)
    product_id: Mapped[int] = mapped_column(ForeignKey("products.id"), nullable=False)
    created_at: Mapped[datetime] = mapped_column(DateTime, server_default=func.now())
    notified_at: Mapped[Optional[datetime]] = mapped_column(DateTime, nullable=True)
    active: Mapped[bool] = mapped_column(Boolean, default=True)


class Order(Base):
    __tablename__ = "orders"
    __table_args__ = (
        UniqueConstraint("idempotency_key", name="uq_order_idempotency"),
        UniqueConstraint("payment_ref", name="uq_order_payment_ref"),
        UniqueConstraint("receipt_file_unique_id", name="uq_receipt_file_unique"),
        UniqueConstraint("receipt_sha256", name="uq_receipt_sha256"),
        UniqueConstraint("receipt_txn_number", name="uq_receipt_txn"),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    user_id: Mapped[int] = mapped_column(Integer, nullable=False, index=True)
    username: Mapped[Optional[str]] = mapped_column(String(64), nullable=True)
    product_id: Mapped[int] = mapped_column(ForeignKey("products.id"), nullable=False)
    quantity: Mapped[int] = mapped_column(Integer, default=1)
    unit_price: Mapped[float] = mapped_column(Float, default=0.0)
    total: Mapped[float] = mapped_column(Float, default=0.0)
    expected_pay_amount: Mapped[Optional[float]] = mapped_column(Float, nullable=True)
    status: Mapped[OrderStatus] = mapped_column(
        Enum(OrderStatus), default=OrderStatus.DRAFT, index=True
    )
    payment_method: Mapped[Optional[PaymentMethod]] = mapped_column(
        Enum(PaymentMethod), nullable=True
    )
    coupon_id: Mapped[Optional[int]] = mapped_column(ForeignKey("coupons.id"), nullable=True)
    coupon_code: Mapped[Optional[str]] = mapped_column(String(64), nullable=True)
    receipt_file_id: Mapped[Optional[str]] = mapped_column(String(255), nullable=True)
    receipt_file_unique_id: Mapped[Optional[str]] = mapped_column(String(255), nullable=True)
    receipt_sha256: Mapped[Optional[str]] = mapped_column(String(64), nullable=True)
    receipt_txn_number: Mapped[Optional[str]] = mapped_column(String(64), nullable=True)
    receipt_type: Mapped[Optional[str]] = mapped_column(String(32), nullable=True)
    remote_order_id: Mapped[Optional[str]] = mapped_column(String(128), nullable=True)
    idempotency_key: Mapped[Optional[str]] = mapped_column(String(64), nullable=True)
    delivery_payload: Mapped[Optional[str]] = mapped_column(Text, nullable=True)  # Fernet
    trust_posted: Mapped[bool] = mapped_column(Boolean, default=False)
    admin_review_msg_id: Mapped[Optional[int]] = mapped_column(Integer, nullable=True)
    payment_ref: Mapped[Optional[str]] = mapped_column(String(255), nullable=True)
    last_error: Mapped[Optional[str]] = mapped_column(Text, nullable=True)
    reminded_30: Mapped[bool] = mapped_column(Boolean, default=False)
    reminded_50: Mapped[bool] = mapped_column(Boolean, default=False)
    expiry_notified: Mapped[bool] = mapped_column(Boolean, default=False)
    fulfillment_alerted: Mapped[bool] = mapped_column(Boolean, default=False)
    margin_alerted: Mapped[bool] = mapped_column(Boolean, default=False)
    cost_at_purchase: Mapped[Optional[float]] = mapped_column(Float, nullable=True)
    delivered_qty: Mapped[int] = mapped_column(Integer, default=0)
    created_at: Mapped[datetime] = mapped_column(DateTime, server_default=func.now())
    updated_at: Mapped[datetime] = mapped_column(
        DateTime, server_default=func.now(), onupdate=func.now()
    )

    product: Mapped["Product"] = relationship(back_populates="orders")


class AppSetting(Base):
    """Key-value settings persisted in SQLite (payment + channel)."""

    __tablename__ = "app_settings"

    key: Mapped[str] = mapped_column(String(64), primary_key=True)
    value: Mapped[str] = mapped_column(Text, default="")


# Known setting keys
SETTING_SHAM_ACCOUNT = "sham_cash_account"
SETTING_SHAM_QR_FILE_ID = "sham_cash_qr_file_id"
SETTING_SYP_RATE = "syp_rate"
SETTING_BINANCE_PAY_ID = "binance_pay_id"
SETTING_USDT_ADDRESS = "usdt_address"
SETTING_USDT_NETWORK = "usdt_network"
SETTING_TRUST_CHANNEL_ID = "trust_channel_id"
SETTING_SUPPORT_USERNAME = "support_username"
SETTING_SHAM_ENABLED = "sham_enabled"
SETTING_BINANCE_ENABLED = "binance_enabled"
SETTING_CRYPTO_ENABLED = "crypto_enabled"
SETTING_SUPPORT_ENABLED = "support_enabled"
SETTING_LANG = "lang"
SETTING_LOW_BALANCE_ALERTED = "storebat_low_balance_alerted"
SETTING_LAST_STOREBAT_BALANCE_ERROR = "storebat_last_balance_error"
SETTING_GATE_API_OUTAGE_ALERTED = "gate_api_outage_alerted"
SETTING_GATE_BOT_NOT_ADMIN_ALERTED = "gate_bot_not_admin_alerted"
SETTING_REFERRAL_BURST_PREFIX = "referral_burst_"

# Official Tether USDT TRC-20 contract on Tron
USDT_TRC20_CONTRACT = "TR7NHqjeKQxGTCi8q8ZY4pL8otSzgjLj6t"

class IconBinding(Base):
    """Admin-editable custom emoji id bindings for UI icon keys."""

    __tablename__ = "icon_bindings"

    key: Mapped[str] = mapped_column(String(64), primary_key=True)
    custom_emoji_id: Mapped[str] = mapped_column(String(128), nullable=False)
    updated_at: Mapped[datetime] = mapped_column(DateTime, server_default=func.now())


STATUS_LABELS_AR = {
    OrderStatus.DRAFT: "مسودة",
    OrderStatus.AWAITING_PAYMENT: "بانتظار الدفع",
    OrderStatus.SHAM_PENDING_REVIEW: "بانتظار مراجعة الإيصال",
    OrderStatus.PAID_AWAITING_FULFILLMENT: "مدفوع — بانتظار التسليم",
    OrderStatus.BUYING: "جاري الشراء",
    OrderStatus.POLLING: "جاري التحضير",
    OrderStatus.AWAITING_MANUAL_DELIVERY: "بانتظار التسليم اليدوي",
    OrderStatus.DELIVERED: "تم التسليم",
    OrderStatus.REJECTED: "مرفوض",
    OrderStatus.CANCELLED: "ملغى",
    OrderStatus.FAILED: "فشل",
    OrderStatus.FAILED_REFUNDABLE: "فشل — يستحق استرجاع",
    OrderStatus.EXPIRED: "منتهي",
    OrderStatus.AWAITING_RECEIPT: "بانتظار الإيصال",
}
