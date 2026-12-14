"""Background alarm execution and notification daemon for DADUS.
Monitors due alarms with 1-second precision, executes audible tones, desktop notifications,
handles system reboot/sleep recovery for missed alarms, and manages recurring schedules.
"""
import time
import threading
import logging
from datetime import datetime, timedelta
from typing import Optional, List, Callable

from app.database.database import get_db_context
from app.database.models import Alarm
from app.voice.tts import get_tts_provider
from app.system import notifications
from app.productivity.outbox import (
    utc_now_naive,
    enqueue_notification,
    dispatch_pending_outbox,
)

logger = logging.getLogger("DADUS.AlarmDaemon")


class AlarmDaemon:
    """Independent background worker daemon for scheduling and firing alarms."""

    def __init__(self, check_interval_seconds: float = 1.0):
        self.check_interval = check_interval_seconds
        self._running = False
        self._wake_event = threading.Event()
        self._check_lock = threading.RLock()
        self._thread: Optional[threading.Thread] = None
        self._listeners: List[Callable[[dict], None]] = []

    def add_listener(self, listener: Callable[[dict], None]) -> None:
        """Register a callback for fired alarms (e.g., UI WebSockets)."""
        self._listeners.append(listener)

    def notify_change(self) -> None:
        """Wakes the background daemon immediately when alarms are added, modified, or cancelled."""
        self._wake_event.set()

    def start(self) -> None:
        """Start the background daemon thread."""
        if self._running:
            return
        self._running = True
        self._wake_event.clear()
        self._thread = threading.Thread(target=self._run_loop, daemon=True, name="DADUS-AlarmDaemon")
        self._thread.start()
        logger.info("Background Alarm Daemon started (event-driven).")

    def stop(self) -> None:
        """Stop the background daemon thread."""
        self._running = False
        self._wake_event.set()
        if self._thread and self._thread.is_alive():
            self._thread.join(timeout=2.0)
        logger.info("Background Alarm Daemon stopped.")

    def _run_loop(self) -> None:
        # Check missed alarms once on startup / reboot recovery
        try:
            self._check_missed_alarms()
        except Exception as ex:
            logger.error(f"Error checking missed alarms during startup: {ex}")

        while self._running:
            try:
                next_due_secs = self._check_due_alarms()
            except Exception as ex:
                logger.error(f"Error in alarm loop: {ex}")
                next_due_secs = self.check_interval

            # Sleep efficiently until next alarm is due, or until wake_event is signalled,
            # with a 60-second safety clamp for clock adjustments / sleep recovery
            wait_time = min(next_due_secs, 60.0) if next_due_secs is not None else 60.0
            wait_time = max(0.05, wait_time)
            self._wake_event.wait(timeout=wait_time)
            self._wake_event.clear()

    def _check_missed_alarms(self) -> None:
        """Identifies alarms that matured while the system was offline, sleeping, or restarting."""
        with self._check_lock:
            self._check_missed_alarms_locked()

    def _next_recurring_target(self, base_time: datetime, recurrence: str) -> Optional[datetime]:
        if recurrence == "daily":
            return base_time + timedelta(days=1)
        if recurrence == "weekdays":
            next_day = base_time + timedelta(days=1)
            while next_day.weekday() >= 5:  # 5=Sat, 6=Sun
                next_day += timedelta(days=1)
            return next_day
        if recurrence == "weekends":
            next_day = base_time + timedelta(days=1)
            while next_day.weekday() < 5:
                next_day += timedelta(days=1)
            return next_day
        return None

    def _schedule_recurring_alarm_if_missing(self, db, label: str, next_target: Optional[datetime], recurrence: str, sound: str) -> None:
        """Schedule the next recurring alarm instance if one doesn't already exist for that target minute."""
        if not next_target:
            return
        min_start = next_target.replace(second=0, microsecond=0)
        min_end = min_start + timedelta(minutes=1)
        existing = db.query(Alarm).filter(
            Alarm.status == "scheduled",
            Alarm.label == label,
            Alarm.target_time >= min_start,
            Alarm.target_time < min_end,
        ).first()
        if existing:
            return
        db.add(Alarm(
            label=label,
            target_time=next_target,
            status="scheduled",
            recurrence=recurrence,
            sound=sound,
            created_at=utc_now_naive(),
        ))

    def _dispatch_outbox(self, play_sound: bool = True) -> Optional[float]:
        return dispatch_pending_outbox(
            source_type="alarm",
            toast_fn=notifications.show_desktop_notification,
            toast_error_fn=notifications.get_last_notification_error,
            tts_factory=get_tts_provider,
            sound_fn=self._play_alarm_sound if play_sound else None,
        )

    def _check_missed_alarms_locked(self) -> None:
        now = datetime.now()
        utc_stamp = utc_now_naive()
        with get_db_context() as db:
            # Alarms older than 2 minutes in the past that are still 'scheduled'
            missed = db.query(Alarm).filter(
                Alarm.status == "scheduled",
                Alarm.target_time < now - timedelta(minutes=2)
            ).all()

            for a in missed:
                orig_target = a.target_time
                diff_mins = int((now - orig_target).total_seconds() // 60)
                time_str = orig_target.strftime("%I:%M %p").lstrip("0")
                label = a.label or "Alarm"
                logger.warning(f"Missed alarm detected: #{a.id} '{label}' scheduled for {time_str} ({diff_mins}m ago)")

                notice = f"Boss, you had a missed alarm: '{label}', scheduled {diff_mins} minutes ago at {time_str}."
                enqueue_notification(
                    db,
                    source_type="alarm",
                    source_id=a.id,
                    dedup_key=f"alarm:missed:{a.id}:{orig_target.isoformat()}",
                    title=label,
                    spoken_text=notice,
                    toast_title="Missed Alarm",
                    toast_message=f"{label} ({time_str}, {diff_mins}m ago)",
                    scheduled_for=orig_target,
                    play_sound=False,
                )

                next_target = self._next_recurring_target(orig_target, a.recurrence or "none")
                if next_target is not None:
                    while next_target <= now:
                        advanced = self._next_recurring_target(next_target, a.recurrence or "none")
                        if not advanced:
                            break
                        next_target = advanced
                    a.target_time = next_target
                    a.triggered_at = utc_stamp
                else:
                    a.status = "missed"
                    a.triggered_at = utc_stamp
            db.flush()

        self._dispatch_outbox(play_sound=False)

    def _check_due_alarms(self) -> Optional[float]:
        """Finds and executes alarms that are due right now."""
        with self._check_lock:
            return self._check_due_alarms_locked()

    def _check_due_alarms_locked(self) -> Optional[float]:
        now = datetime.now()
        utc_stamp = utc_now_naive()
        fired_payloads = []
        next_diff: Optional[float] = None

        with get_db_context() as db:
            due_alarms = db.query(Alarm).filter(
                Alarm.status == "scheduled",
                Alarm.target_time <= now
            ).all()

            for a in due_alarms:
                orig_target = a.target_time
                a.status = "triggered"
                a.triggered_at = utc_stamp
                fired_payloads.append(a.to_dict())

                time_str = orig_target.strftime("%I:%M %p").lstrip("0")
                label = a.label or "Alarm"
                logger.info(f"Triggering alarm #{a.id}: '{label}' at {time_str}")

                spoken_alert = f"Boss, your {time_str} alarm for {label} is ringing!"
                enqueue_notification(
                    db,
                    source_type="alarm",
                    source_id=a.id,
                    dedup_key=f"alarm:due:{a.id}:{orig_target.isoformat()}",
                    title=label,
                    spoken_text=spoken_alert,
                    toast_title=f"DADUS Alarm: {label}",
                    toast_message=f"It is {time_str}. Time for: {label}.",
                    scheduled_for=orig_target,
                    play_sound=True,
                )

                next_target = self._next_recurring_target(orig_target, a.recurrence or "none")
                self._schedule_recurring_alarm_if_missing(
                    db, label=label, next_target=next_target, recurrence=a.recurrence or "none", sound=a.sound or "default"
                )

            db.flush()

            # Calculate seconds to next closest upcoming alarm for optimal event-driven sleeping
            next_alarm = db.query(Alarm).filter(
                Alarm.status == "scheduled",
                Alarm.target_time > now
            ).order_by(Alarm.target_time.asc()).first()

            if next_alarm:
                next_diff = max(0.0, (next_alarm.target_time - datetime.now()).total_seconds())

        for alarm_data in fired_payloads:
            for listener in self._listeners:
                try:
                    listener(alarm_data)
                except Exception:
                    pass

        retry_diff = self._dispatch_outbox(play_sound=True)
        if retry_diff is not None:
            return retry_diff if next_diff is None else min(next_diff, retry_diff)
        return next_diff

    def _play_alarm_sound(self) -> None:
        """Plays an audible alarm sound via Windows system sound or chime."""
        def _sound_thread():
            try:
                import winsound
                # Play audible 3-beep alarm chime
                for freq in [1000, 1200, 1500]:
                    winsound.Beep(freq, 250)
                    time.sleep(0.05)
            except Exception as ex:
                logger.debug(f"Could not play native alarm beep: {ex}")

        threading.Thread(target=_sound_thread, daemon=True).start()


alarm_daemon = AlarmDaemon()

