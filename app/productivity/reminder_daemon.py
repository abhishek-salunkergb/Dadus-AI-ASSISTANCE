"""Background reminder and notification daemon for DADUS.
Monitors due reminders, handles application restarts/missed reminders, and advances recurring schedules.
"""
import threading
import time
import logging
from datetime import datetime, timedelta
from typing import Optional
from app.database.database import get_db_context
from app.database.models import Reminder
import app.voice.tts as _tts_module
from app.system import notifications
from app.productivity.outbox import (
    utc_now_naive,
    enqueue_notification,
    dispatch_pending_outbox,
)

logger = logging.getLogger("DADUS.ReminderDaemon")

def get_tts_provider(*args, **kwargs):
    return _tts_module.get_tts_provider(*args, **kwargs)

class ReminderDaemon:
    """Background worker daemon for reminders."""

    def __init__(self, check_interval_seconds: int = 10):
        self.check_interval = check_interval_seconds
        self._running = False
        self._wake_event = threading.Event()
        self._check_lock = threading.RLock()
        self._thread: Optional[threading.Thread] = None

    def notify_change(self) -> None:
        """Wake daemon immediately when reminders are created or updated."""
        self._wake_event.set()

    def start(self) -> None:
        """Start the background daemon thread."""
        if self._running:
            return
        self._running = True
        self._wake_event.clear()
        self._thread = threading.Thread(target=self._run_loop, daemon=True, name="DADUS-ReminderDaemon")
        self._thread.start()
        logger.info("Background Reminder Daemon started (event-driven).")

    def stop(self) -> None:
        """Stop daemon thread."""
        self._running = False
        self._wake_event.set()
        if self._thread and self._thread.is_alive():
            self._thread.join(timeout=2.0)
        logger.info("Background Reminder Daemon stopped.")

    def _run_loop(self) -> None:
        # Check missed reminders once on startup
        try:
            self._check_missed_reminders()
        except Exception as ex:
            logger.error(f"Error checking missed reminders: {ex}")

        while self._running:
            try:
                next_due_secs = self._check_due_reminders()
            except Exception as ex:
                logger.error(f"Error in reminder loop: {ex}")
                next_due_secs = self.check_interval

            wait_time = min(next_due_secs, 60.0) if next_due_secs is not None else 60.0
            wait_time = max(0.5, wait_time)
            self._wake_event.wait(timeout=wait_time)
            self._wake_event.clear()

    def _check_missed_reminders(self) -> None:
        """Find reminders that matured while shut down, enqueue outbox atomically, and dispatch."""
        with self._check_lock:
            now = datetime.now()
            utc_stamp = utc_now_naive()
            with get_db_context() as db:
                missed = db.query(Reminder).filter(
                    Reminder.status == "pending",
                    Reminder.target_time < now - timedelta(minutes=5)
                ).all()

                for r in missed:
                    orig_target = r.target_time
                    diff_mins = int((now - orig_target).total_seconds() // 60)
                    title_snap = r.title
                    notice = f"Boss, you had a missed reminder: '{title_snap}', scheduled {diff_mins} minutes ago."
                    dedup_key = f"reminder:missed:{r.id}:{orig_target.isoformat()}"

                    enqueue_notification(
                        db,
                        source_type="reminder",
                        source_id=r.id,
                        dedup_key=dedup_key,
                        title=title_snap,
                        spoken_text=notice,
                        toast_title="Missed Reminder",
                        toast_message=f"{title_snap} ({diff_mins}m ago)",
                        scheduled_for=orig_target,
                        play_sound=False,
                    )
                    logger.warning(f"Missed reminder queued: {title_snap}")

                    if r.recurrence == "daily":
                        next_t = orig_target + timedelta(days=1)
                        while next_t <= now:
                            next_t += timedelta(days=1)
                        r.target_time = next_t
                        r.last_notified_at = utc_stamp
                    elif r.recurrence == "weekly":
                        next_t = orig_target + timedelta(weeks=1)
                        while next_t <= now:
                            next_t += timedelta(weeks=1)
                        r.target_time = next_t
                        r.last_notified_at = utc_stamp
                    else:
                        r.status = "completed"
                        r.last_notified_at = utc_stamp
                db.flush()

            self._dispatch_outbox()

    def _dispatch_outbox(self) -> Optional[float]:
        """Deliver any pending reminder notifications with independent TTS/toast retry."""
        return dispatch_pending_outbox(
            source_type="reminder",
            toast_fn=notifications.show_desktop_notification,
            toast_error_fn=notifications.get_last_notification_error,
            tts_factory=get_tts_provider,
        )

    def _check_due_reminders(self) -> Optional[float]:
        """Find due reminders, atomically enqueue outbox notifications + recurrence updates, then dispatch."""
        with self._check_lock:
            now = datetime.now()
            utc_stamp = utc_now_naive()
            next_diff: Optional[float] = None
            with get_db_context() as db:
                due = db.query(Reminder).filter(
                    Reminder.status == "pending",
                    Reminder.target_time <= now
                ).all()

                for r in due:
                    orig_target = r.target_time
                    title_snap = r.title
                    alert = f"Boss, reminder: {title_snap}."
                    dedup_key = f"reminder:due:{r.id}:{orig_target.isoformat()}"

                    enqueue_notification(
                        db,
                        source_type="reminder",
                        source_id=r.id,
                        dedup_key=dedup_key,
                        title=title_snap,
                        spoken_text=alert,
                        toast_title="DADUS Reminder",
                        toast_message=title_snap,
                        scheduled_for=orig_target,
                        play_sound=False,
                    )
                    logger.info(f"Firing reminder alert (outbox queued): '{title_snap}'")

                    if r.recurrence == "daily":
                        next_t = orig_target + timedelta(days=1)
                        while next_t <= now:
                            next_t += timedelta(days=1)
                        r.target_time = next_t
                        r.last_notified_at = utc_stamp
                    elif r.recurrence == "weekly":
                        next_t = orig_target + timedelta(weeks=1)
                        while next_t <= now:
                            next_t += timedelta(weeks=1)
                        r.target_time = next_t
                        r.last_notified_at = utc_stamp
                    else:
                        r.status = "completed"
                        r.last_notified_at = utc_stamp
                db.flush()

                next_rem = db.query(Reminder).filter(
                    Reminder.status == "pending",
                    Reminder.target_time > now
                ).order_by(Reminder.target_time.asc()).first()

                if next_rem:
                    next_diff = max(0.0, (next_rem.target_time - datetime.now()).total_seconds())

            retry_diff = self._dispatch_outbox()
            if retry_diff is not None:
                return retry_diff if next_diff is None else min(next_diff, retry_diff)
            return next_diff

reminder_daemon = ReminderDaemon()
