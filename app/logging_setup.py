from __future__ import annotations

import logging
import re
from logging.handlers import RotatingFileHandler
from pathlib import Path

_SECRET_RE = re.compile(
    r"(?i)(bot_token|api[_-]?key|api[_-]?secret|fernet(?:_key)?|password|authorization|"
    r"x-reseller-key|bearer)\s*[:=]\s*([^\s,;]+)"
)
_LONG_TOKEN_RE = re.compile(r"\b\d{6,12}:[A-Za-z0-9_-]{15,}\b")
_HEX64_RE = re.compile(r"\b[a-fA-F0-9]{64}\b")
_FERNET_B64_RE = re.compile(r"\b[A-Za-z0-9_-]{43}=\b")
_KNOWN_SECRETS: set[str] = set()


def register_secret_values(*values: str) -> None:
    """Register raw secret strings so they are scrubbed even if unlabeled."""
    for v in values:
        v = (v or "").strip()
        if len(v) >= 8:
            _KNOWN_SECRETS.add(v)


class SecretMaskFilter(logging.Filter):
    def filter(self, record: logging.LogRecord) -> bool:
        try:
            msg = record.getMessage()
        except Exception:
            return True
        masked = _SECRET_RE.sub(r"\1=***", msg)
        masked = _LONG_TOKEN_RE.sub("***BOT_TOKEN***", masked)
        masked = _FERNET_B64_RE.sub("***FERNET***", masked)
        for secret in _KNOWN_SECRETS:
            if secret in masked:
                masked = masked.replace(secret, "***")
        # Do not mask short ids; mask likely txids in log lines labeled credential/secret
        if "credential" in masked.lower() or "password" in masked.lower() or "delivery" in masked.lower():
            masked = _HEX64_RE.sub("***", masked)
            if "enc:" in masked:
                masked = re.sub(r"enc:[A-Za-z0-9+/=_-]+", "enc:***", masked)
        record.msg = masked
        record.args = ()
        return True


def setup_logging(log_dir: str = "./data/logs") -> None:
    Path(log_dir).mkdir(parents=True, exist_ok=True)
    try:
        from app.config import get_settings

        cfg = get_settings()
        register_secret_values(
            cfg.bot_token,
            cfg.storebat_api_key,
            cfg.fernet_key,
            cfg.binance_api_key,
            cfg.binance_api_secret,
            cfg.usdt_api_key,
            cfg.admin_bot_token,
        )
    except Exception:
        pass

    root = logging.getLogger()
    root.setLevel(logging.INFO)
    fmt = logging.Formatter(
        "%(asctime)s %(levelname)s %(name)s: %(message)s"
    )
    mask = SecretMaskFilter()

    sh = logging.StreamHandler()
    sh.setFormatter(fmt)
    sh.addFilter(mask)

    fh = RotatingFileHandler(
        Path(log_dir) / "bot.log",
        maxBytes=5_000_000,
        backupCount=5,
        encoding="utf-8",
    )
    fh.setFormatter(fmt)
    fh.addFilter(mask)

    root.handlers.clear()
    root.addHandler(sh)
    root.addHandler(fh)
