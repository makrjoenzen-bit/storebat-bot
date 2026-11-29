from __future__ import annotations

import asyncio
import logging
import shutil
from datetime import datetime, timezone
from pathlib import Path
from typing import Optional

import aiosqlite

from app.config import get_settings

logger = logging.getLogger(__name__)


def _db_path_from_url(url: str) -> Optional[Path]:
    if "sqlite" not in url or ":memory:" in url:
        return None
    part = url.split("sqlite+aiosqlite:///", 1)[-1]
    return Path(part)


async def create_backup(
    *,
    dest_dir: str | Path = "./data/backups",
    keep: int | None = None,
) -> Optional[Path]:
    """
    SQLite online backup into ./data/backups. Never embeds FERNET_KEY
    (key lives only in env — backup is ciphertext-only for credentials).
    """
    cfg = get_settings()
    src = _db_path_from_url(cfg.database_url)
    if src is None or not src.exists():
        logger.warning("Backup skipped: no on-disk SQLite")
        return None

    dest_root = Path(dest_dir)
    dest_root.mkdir(parents=True, exist_ok=True)
    stamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")
    dest = dest_root / f"store_{stamp}.db"

    async with aiosqlite.connect(src.as_posix()) as source:
        async with aiosqlite.connect(dest.as_posix()) as target:
            await source.backup(target)

    keep_n = keep if keep is not None else cfg.backup_keep
    backups = sorted(dest_root.glob("store_*.db"), key=lambda p: p.stat().st_mtime)
    while len(backups) > keep_n:
        old = backups.pop(0)
        try:
            old.unlink()
        except OSError:
            pass
    logger.info("Backup created: %s", dest)
    return dest


async def backup_loop(
    bot=None,
    *,
    stop_event: Optional[asyncio.Event] = None,
) -> None:
    cfg = get_settings()
    interval = max(1, cfg.backup_interval_hours) * 3600
    while True:
        if stop_event and stop_event.is_set():
            return
        try:
            path = await create_backup()
            if (
                path
                and cfg.backup_send_to_admin
                and bot is not None
                and cfg.admin_ids
            ):
                # Send raw DB file (credentials are Fernet-encrypted; key NOT included)
                from aiogram.types import FSInputFile

                for admin_id in cfg.admin_ids[:1]:
                    try:
                        await bot.send_document(
                            admin_id,
                            FSInputFile(path.as_posix()),
                            caption=(
                                "🗄 DB backup (Fernet key NOT included — "
                                "store FERNET_KEY separately)"
                            ),
                        )
                    except Exception:
                        logger.exception("backup send failed")
        except Exception:
            logger.exception("backup_loop failed")
        try:
            await asyncio.wait_for(
                (stop_event.wait() if stop_event else asyncio.sleep(interval)),
                timeout=interval,
            )
            if stop_event and stop_event.is_set():
                return
        except asyncio.TimeoutError:
            continue


def restore_backup(backup_path: Path, target_path: Path) -> None:
    """Copy a backup file over the live DB path (caller must stop the bot)."""
    shutil.copy2(backup_path, target_path)
