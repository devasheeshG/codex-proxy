"""Persistent notification outbox worker with bounded Telegram retries."""

import time

from app.logger import configure_logging, get_logger
from app.utils import notifications
from app.utils.postgres import get_db_cm

logger = get_logger()


def dispatch_available(limit: int = 20) -> int:
    delivered = 0
    for _ in range(limit):
        with get_db_cm() as db:
            if not notifications.deliver_pending_once(db):
                break
            delivered += 1
    return delivered


def enqueue_reports() -> int:
    with get_db_cm() as db:
        return notifications.enqueue_scheduled_reports(db)


def main() -> None:
    configure_logging()
    logger.info("Notification dispatcher started")
    while True:
        try:
            enqueue_reports()
            processed = dispatch_available()
        except Exception:  # noqa: BLE001
            logger.exception("Notification dispatch cycle failed")
            processed = 0
        time.sleep(0.5 if processed else 2.0)


if __name__ == "__main__":
    main()
