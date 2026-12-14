"""Windows native desktop notification provider for DADUS.
Delivers non-blocking toast notifications directly to the Windows Action Center/Notification Area.
"""
import sys
import time
import subprocess
import threading
import logging
from typing import Optional, Dict

logger = logging.getLogger("DADUS.Notifications")

_LAST_ERROR: Optional[str] = None
_RECENT_NOTIFICATIONS: Dict[str, float] = {}
_NOTIF_LOCK = threading.Lock()


def get_last_notification_error() -> Optional[str]:
    """Return the most recent notification dispatch error, if any."""
    return _LAST_ERROR


def show_desktop_notification(
    title: str,
    message: str,
    app_id: str = "DADUS AI Assistant",
    async_mode: bool = True
) -> bool:
    """
    Displays a native Windows toast notification.
    When async_mode=False, returns True only if PowerShell toast invocation succeeded.
    When async_mode=True, deduplicates rapid identical notifications and records any worker error.
    """
    global _LAST_ERROR
    if sys.platform != "win32":
        _LAST_ERROR = "UNSUPPORTED_PLATFORM"
        return False

    dedup_key = f"{title}::{message}"
    now = time.monotonic()
    with _NOTIF_LOCK:
        last_ts = _RECENT_NOTIFICATIONS.get(dedup_key)
        if last_ts is not None and (now - last_ts) < 1.5:
            return True
        _RECENT_NOTIFICATIONS[dedup_key] = now

    def _dispatch() -> bool:
        global _LAST_ERROR
        try:
            safe_title = title.replace("`", "``").replace("'", "''").replace('"', '`"')
            safe_msg = message.replace("`", "``").replace("'", "''").replace('"', '`"')

            ps_script = (
                "[Windows.UI.Notifications.ToastNotificationManager, Windows.UI.Notifications, ContentType = WindowsRuntime] | Out-Null; "
                "$template = [Windows.UI.Notifications.ToastNotificationManager]::GetTemplateContent([Windows.UI.Notifications.ToastTemplateType]::ToastText02); "
                "$textNodes = $template.GetElementsByTagName('text'); "
                f"$textNodes.Item(0).AppendChild($template.CreateTextNode('{safe_title}')) | Out-Null; "
                f"$textNodes.Item(1).AppendChild($template.CreateTextNode('{safe_msg}')) | Out-Null; "
                f"$notifier = [Windows.UI.Notifications.ToastNotificationManager]::CreateToastNotifier('{app_id}'); "
                "$notification = [Windows.UI.Notifications.ToastNotification]::new($template); "
                "$notifier.Show($notification);"
            )

            CREATE_NO_WINDOW = 0x08000000
            proc = subprocess.run(
                ["powershell.exe", "-NoProfile", "-NonInteractive", "-WindowStyle", "Hidden", "-Command", ps_script],
                creationflags=CREATE_NO_WINDOW,
                timeout=5,
                capture_output=True,
                text=True
            )
            if isinstance(proc.returncode, int) and proc.returncode != 0:
                _LAST_ERROR = (proc.stderr or f"Toast process exited with code {proc.returncode}").strip()
                logger.warning(f"Desktop notification failed: {_LAST_ERROR}")
                return False
            _LAST_ERROR = None
            logger.debug(f"Desktop toast sent: '{title}' - '{message}'")
            return True
        except Exception as ex:
            _LAST_ERROR = str(ex)
            logger.warning(f"Desktop notification failed: {ex}")
            return False

    if async_mode:
        threading.Thread(target=_dispatch, daemon=True).start()
        return True
    return _dispatch()

notify_user = show_desktop_notification

