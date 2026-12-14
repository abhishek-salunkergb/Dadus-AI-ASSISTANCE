"""Transactional notification outbox helpers for durable Reminder and Alarm delivery."""
import logging
from datetime import datetime, timedelta, timezone
from typing import Callable, Optional

from app.database.database import get_db_context
from app.database.models import NotificationOutbox

logger = logging.getLogger("DADUS.Outbox")

MAX_NOTIFICATION_ATTEMPTS = 5


def utc_now() -> datetime:
    """Return current timezone-aware UTC timestamp."""
    return datetime.now(timezone.utc)


def utc_now_naive() -> datetime:
    """Return UTC timestamp without tzinfo for reliable SQLite DateTime comparisons."""
    return utc_now().replace(tzinfo=None)


def as_utc(dt: Optional[datetime]) -> Optional[datetime]:
    """Ensure a datetime retrieved from SQLite carries explicit UTC tzinfo when present."""
    if dt is None:
        return None
    if dt.tzinfo is None:
        return dt.replace(tzinfo=timezone.utc)
    return dt.astimezone(timezone.utc)


def enqueue_notification(
    db,
    *,
    source_type: str,
    source_id: Optional[int],
    dedup_key: str,
    title: str,
    spoken_text: str,
    toast_title: str,
    toast_message: str,
    scheduled_for: datetime,
    play_sound: bool = False,
) -> Optional[NotificationOutbox]:
    """Insert a deduplicated pending notification inside the caller's active transaction."""
    existing = db.query(NotificationOutbox).filter(NotificationOutbox.dedup_key == dedup_key).first()
    if existing:
        return None

    sched_utc = (
        scheduled_for.astimezone(timezone.utc).replace(tzinfo=None)
        if scheduled_for.tzinfo is not None
        else scheduled_for
    )
    entry = NotificationOutbox(
        source_type=source_type,
        source_id=source_id,
        dedup_key=dedup_key,
        title=title,
        spoken_text=spoken_text,
        toast_title=toast_title,
        toast_message=toast_message,
        play_sound=bool(play_sound),
        scheduled_for=sched_utc,
        status="pending",
        toast_delivered=False,
        tts_delivered=False,
        attempt_count=0,
        next_retry_at=None,
        created_at=utc_now_naive(),
    )
    db.add(entry)
    return entry


def dispatch_pending_outbox(
    *,
    source_type: str,
    toast_fn: Callable[..., bool],
    tts_factory: Callable[[], object],
    toast_error_fn: Optional[Callable[[], Optional[str]]] = None,
    sound_fn: Optional[Callable[[], None]] = None,
    max_attempts: int = MAX_NOTIFICATION_ATTEMPTS,
) -> Optional[float]:
    """Deliver pending outbox items with independent toast/TTS tracking and retry backoff.

    Returns seconds until the earliest remaining pending retry, or None if queue is clear.
    """
    now_naive = utc_now_naive()
    with get_db_context() as db:
        pending_items = (
            db.query(NotificationOutbox)
            .filter(
                NotificationOutbox.source_type == source_type,
                NotificationOutbox.status == "pending",
            )
            .order_by(NotificationOutbox.id.asc())
            .all()
        )
        due_ids = [
            item.id
            for item in pending_items
            if item.next_retry_at is None or item.next_retry_at <= now_naive
        ]

    earliest_retry_secs: Optional[float] = None
    for item_id in due_ids:
        with get_db_context() as db:
            item = db.query(NotificationOutbox).filter(NotificationOutbox.id == item_id).first()
            if not item or item.status != "pending":
                continue

            errors = []

            if item.play_sound and sound_fn and item.attempt_count == 0:
                try:
                    sound_fn()
                except Exception as ex:
                    logger.debug(f"Outbox #{item.id} sound playback warning: {ex}")

            # 1. TTS channel (independent)
            if not item.tts_delivered:
                try:
                    tts = tts_factory()
                    if tts is None:
                        raise RuntimeError("TTS provider unavailable")
                    spk_res = tts.speak(item.spoken_text, async_mode=True)
                    if spk_res is False:
                        raise RuntimeError("TTS speak returned False")
                    item.tts_delivered = True
                except Exception as ex:
                    errors.append(f"tts: {ex}")
                    logger.warning(f"Outbox #{item.id} TTS delivery failed for '{item.title}': {ex}")

            # 2. Desktop notification channel (independent)
            if not item.toast_delivered:
                try:
                    ok = toast_fn(
                        title=item.toast_title,
                        message=item.toast_message,
                        async_mode=False,
                    )
                    if ok is False:
                        err_msg = toast_error_fn() if toast_error_fn else None
                        raise RuntimeError(err_msg or "Desktop toast returned False")
                    item.toast_delivered = True
                except Exception as ex:
                    errors.append(f"toast: {ex}")
                    logger.warning(f"Outbox #{item.id} desktop toast failed for '{item.title}': {ex}")

            if item.toast_delivered and item.tts_delivered:
                item.status = "delivered"
                item.delivered_at = utc_now_naive()
                item.next_retry_at = None
                item.last_error = None
            else:
                item.attempt_count += 1
                item.last_error = "; ".join(errors) if errors else "Delivery incomplete"
                if item.attempt_count >= max_attempts:
                    item.status = "failed"
                    item.next_retry_at = None
                    logger.error(f"Outbox #{item.id} permanently failed after {item.attempt_count} attempts: {item.last_error}")
                else:
                    delay_secs = min(60, 2 ** item.attempt_count)
                    item.next_retry_at = utc_now_naive() + timedelta(seconds=delay_secs)
                    if earliest_retry_secs is None or delay_secs < earliest_retry_secs:
                        earliest_retry_secs = float(delay_secs)
            db.flush()

    return earliest_retry_secs
