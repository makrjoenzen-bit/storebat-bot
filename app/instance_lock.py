from __future__ import annotations

import atexit
import logging
import os
from pathlib import Path

logger = logging.getLogger(__name__)

_lock_path: Path | None = None
_fh = None


def acquire_instance_lock(path: str = "./data/bot.lock") -> None:
    """Prevent two processes with the same bot from polling (best-effort file lock)."""
    global _lock_path, _fh
    p = Path(path)
    p.parent.mkdir(parents=True, exist_ok=True)
    _lock_path = p
    _fh = open(p, "a+", encoding="utf-8")
    try:
        if os.name == "nt":
            import msvcrt

            _fh.seek(0)
            msvcrt.locking(_fh.fileno(), msvcrt.LK_NBLCK, 1)
        else:
            import fcntl

            fcntl.flock(_fh.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
        _fh.seek(0)
        _fh.truncate()
        _fh.write(str(os.getpid()))
        _fh.flush()
    except OSError as exc:
        raise SystemExit(
            f"Another bot instance holds {_lock_path} (TelegramConflict risk): {exc}"
        ) from exc
    atexit.register(release_instance_lock)


def release_instance_lock() -> None:
    global _fh, _lock_path
    if _fh is None:
        return
    try:
        if os.name == "nt":
            import msvcrt

            _fh.seek(0)
            msvcrt.locking(_fh.fileno(), msvcrt.LK_UNLCK, 1)
        else:
            import fcntl

            fcntl.flock(_fh.fileno(), fcntl.LOCK_UN)
        _fh.close()
    except Exception:
        logger.debug("lock release failed", exc_info=True)
    _fh = None
