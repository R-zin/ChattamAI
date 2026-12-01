"""Background loop that periodically runs the amendment check."""

from __future__ import annotations

import logging
import threading
from typing import Optional

from app.config import get_settings

logger = logging.getLogger(__name__)

_FIRST_RUN_DELAY_S = 60.0
_stop = threading.Event()
_thread: Optional[threading.Thread] = None


def _loop(interval_s: float) -> None:
    from app.amendments.service import run_check_and_record
    from app.services.database import SessionLocal

    delay = _FIRST_RUN_DELAY_S
    while not _stop.wait(delay):
        db = SessionLocal()
        try:
            summary = run_check_and_record(db)
            if summary.get("new"):
                logger.info(
                    "Amendment check staged %d document(s)", len(summary["new"])
                )
        except Exception:  # noqa: BLE001 - keep the loop alive
            logger.exception("Amendment check failed")
        finally:
            db.close()
        delay = interval_s


def start_amendment_scheduler(app=None) -> Optional[threading.Thread]:
    """Start the loop when sync is enabled and the interval is positive."""
    global _thread
    settings = get_settings()
    hours = settings.amendment_check_interval_hours
    if not settings.amendment_sync_enabled or hours <= 0:
        logger.info("Amendment sync scheduler disabled")
        return None
    if _thread is not None and _thread.is_alive():
        return _thread
    _stop.clear()
    _thread = threading.Thread(
        target=_loop,
        args=(hours * 3600.0,),
        name="amendment-sync",
        daemon=True,
    )
    _thread.start()
    return _thread


def stop_amendment_scheduler() -> None:
    _stop.set()
