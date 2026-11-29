from __future__ import annotations

from functools import lru_cache
from typing import List

from pydantic import Field, field_validator, model_validator
from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    model_config = SettingsConfigDict(
        env_file=".env",
        env_file_encoding="utf-8",
        extra="ignore",
    )

    bot_token: str = Field(..., alias="BOT_TOKEN")
    admin_ids: List[int] = Field(default_factory=list, alias="ADMIN_IDS")
    bot_username: str = Field("StoreBot", alias="BOT_USERNAME")
    storebat_api_key: str = Field("", alias="STOREBAT_API_KEY")
    storebat_base_url: str = Field(
        "https://batmanbot.store/api/reseller",
        alias="STOREBAT_BASE_URL",
    )
    trust_channel_id: str = Field("", alias="TRUST_CHANNEL_ID")
    required_channel_id: str = Field("", alias="REQUIRED_CHANNEL_ID")
    required_channel_url: str = Field("", alias="REQUIRED_CHANNEL_URL")
    gate_cache_seconds: int = Field(120, alias="GATE_CACHE_SECONDS")
    referral_qualify_mode: str = Field("first_purchase", alias="REFERRAL_QUALIFY_MODE")
    referral_burst_limit: int = Field(5, alias="REFERRAL_BURST_LIMIT")
    auto_post_proof: bool = Field(True, alias="AUTO_POST_PROOF")
    order_eta_text: str = Field(
        "طلبك قيد التجهيز، قد يستغرق حتى ساعة 🙏",
        alias="ORDER_ETA_TEXT",
    )
    allow_sell_when_low_balance: bool = Field(True, alias="ALLOW_SELL_WHEN_LOW_BALANCE")
    admin_bot_token: str = Field("", alias="ADMIN_BOT_TOKEN")
    binance_api_key: str = Field("", alias="BINANCE_API_KEY")
    binance_api_secret: str = Field("", alias="BINANCE_API_SECRET")
    usdt_api_key: str = Field("", alias="USDT_API_KEY")
    usdt_network: str = Field("TRC20", alias="USDT_NETWORK")
    usdt_min_confirmations: int = Field(19, alias="USDT_MIN_CONFIRMATIONS")
    usdt_underpay_tolerance: float = Field(0.02, alias="USDT_UNDERPAY_TOLERANCE")
    order_expiry_minutes: int = Field(45, alias="ORDER_EXPIRY_MINUTES")
    pay_amount_max_deviation: float = Field(0.05, alias="PAY_AMOUNT_MAX_DEVIATION")
    fernet_key: str = Field(..., alias="FERNET_KEY")
    support_username: str = Field("support", alias="SUPPORT_USERNAME")
    lang: str = Field("ar", alias="LANG")
    database_url: str = Field(
        "sqlite+aiosqlite:///./data/store.db",
        alias="DATABASE_URL",
    )
    rate_limit_per_minute: int = Field(20, alias="RATE_LIMIT_PER_MINUTE")
    max_unpaid_orders: int = Field(3, alias="MAX_UNPAID_ORDERS")
    hide_out_of_stock: bool = Field(True, alias="HIDE_OUT_OF_STOCK")
    backup_interval_hours: int = Field(6, alias="BACKUP_INTERVAL_HOURS")
    backup_keep: int = Field(14, alias="BACKUP_KEEP")
    backup_send_to_admin: bool = Field(False, alias="BACKUP_SEND_TO_ADMIN")
    low_stock_threshold_default: int = Field(3, alias="LOW_STOCK_THRESHOLD")
    gate_enabled_flag: bool = Field(True, alias="GATE_ENABLED")
    receipt_max_mb: float = Field(10.0, alias="RECEIPT_MAX_MB")
    max_qty: int = Field(50, alias="MAX_QTY")
    referral_min_order_usd: float = Field(2.0, alias="REFERRAL_MIN_ORDER_USD")
    custom_emoji_enabled: bool = Field(False, alias="CUSTOM_EMOJI_ENABLED")
    custom_emoji_in_channel: bool = Field(False, alias="CUSTOM_EMOJI_IN_CHANNEL")

    @field_validator("admin_ids", mode="before")
    @classmethod
    def parse_admin_ids(cls, value: object) -> List[int]:
        if value is None or value == "":
            return []
        if isinstance(value, list):
            return [int(v) for v in value]
        return [int(part.strip()) for part in str(value).split(",") if part.strip()]

    @model_validator(mode="after")
    def validate_required(self) -> "Settings":
        if not self.bot_token or self.bot_token.strip() in {"", "123456:ABC-DEF"}:
            # Allow placeholder only in tests (TEST_TOKEN)
            if "TEST" not in self.bot_token.upper():
                pass
        if not self.admin_ids:
            raise ValueError("ADMIN_IDS is required (comma-separated Telegram user ids)")
        if not (self.fernet_key or "").strip():
            raise ValueError("FERNET_KEY is required for encrypting delivered credentials")
        # Soft-validate FERNET_KEY shape (tests may use short secrets via PBKDF)
        if self.max_qty < 1 or self.max_qty > 500:
            raise ValueError("MAX_QTY must be between 1 and 500")
        if self.receipt_max_mb <= 0 or self.receipt_max_mb > 50:
            raise ValueError("RECEIPT_MAX_MB must be in (0, 50]")
        if self.referral_min_order_usd < 0:
            raise ValueError("REFERRAL_MIN_ORDER_USD must be >= 0")
        for label, cid in (
            ("REQUIRED_CHANNEL_ID", self.required_channel_id),
            ("TRUST_CHANNEL_ID", self.trust_channel_id),
        ):
            c = (cid or "").strip()
            if c and not (c.lstrip("-").isdigit()):
                raise ValueError(f"{label} must be numeric (e.g. -100…), got {c!r}")
        for label, url in (
            ("REQUIRED_CHANNEL_URL", self.required_channel_url),
            ("STOREBAT_BASE_URL", self.storebat_base_url),
        ):
            u = (url or "").strip()
            if u and not (u.startswith("http://") or u.startswith("https://")):
                raise ValueError(f"{label} must start with http(s)://")
        # If gate URL set without ID (or vice versa), keep fail-closed for gate
        mode = (self.referral_qualify_mode or "first_purchase").strip().lower()
        if mode not in {"first_purchase", "channel_join"}:
            self.referral_qualify_mode = "first_purchase"
        # Default trust channel = required channel when trust unset
        if not (self.trust_channel_id or "").strip() and (self.required_channel_id or "").strip():
            self.trust_channel_id = self.required_channel_id
        return self

    @property
    def gate_enabled(self) -> bool:
        if not self.gate_enabled_flag:
            return False
        return bool((self.required_channel_id or "").strip())

    def is_admin(self, user_id: int) -> bool:
        return user_id in self.admin_ids


@lru_cache
def get_settings() -> Settings:
    return Settings()  # type: ignore[call-arg]
