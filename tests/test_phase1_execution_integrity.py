"""Phase 1 Execution Integrity & Real-World Verification Tests.
Covers all 9 defect groups: Bluetooth, Android adapter, Speaker verification, Music,
Browser launching, Media controls, Contacts/WhatsApp, Log cleanup, and Hotkey/Notifications.
"""
import os
import sys
import time
from pathlib import Path
from unittest.mock import patch, MagicMock
import pytest

from app.tools.base import ToolResult, ExecutionStatus
from app.tools.system import ToggleBluetoothTool
from app.tools.music import MusicManager, PlayMusicTool
from app.tools.browser import launch_browser_url_verified, OpenBrowserTool, _RECENT_LAUNCHES
from app.tools.media import PauseMusicTool, ResumeMusicTool, SkipMusicTrackTool
from app.tools.contacts import CallContactTool, MessageContactTool
from app.tools.logs import CleanLogsTool
from app.platform.android import AndroidPlatformAdapter
from app.security.identity import IdentityManager
from app.system.hotkey import GlobalHotkeyListener
from app.system.notifications import show_desktop_notification, get_last_notification_error
from app.database.database import get_db_context
from app.database.models import Contact
from app.config.settings import settings


# =====================================================================
# A. Bluetooth Radio Verification
# =====================================================================
def test_bluetooth_already_on_returns_verified():
    with patch("app.tools.system._query_bluetooth_radio_state", return_value=("On", None)):
        res = ToggleBluetoothTool().execute(enable=True)
        assert res.success is True
        assert res.execution_status == ExecutionStatus.VERIFIED
        assert "already on" in res.message.lower()


def test_bluetooth_unsupported_hardware():
    with patch("app.tools.system._query_bluetooth_radio_state", return_value=(None, "UNSUPPORTED_NO_RADIO")):
        res = ToggleBluetoothTool().execute(enable=True)
        assert res.success is False
        assert res.execution_status == ExecutionStatus.UNSUPPORTED


def test_bluetooth_state_unchanged_fails_truthfully():
    states = iter(["On", "On"])
    with patch("app.tools.system._query_bluetooth_radio_state", side_effect=lambda: (next(states), None)), \
         patch("app.tools.system._set_bluetooth_radio_state", return_value=(True, None)):
        res = ToggleBluetoothTool().execute(enable=False)
        assert res.success is False
        assert res.execution_status == ExecutionStatus.FAILED
        assert res.error == "BLUETOOTH_STATE_UNCHANGED"


def test_bluetooth_access_denied_fails():
    with patch("app.tools.system._query_bluetooth_radio_state", return_value=("Off", None)), \
         patch("app.tools.system._set_bluetooth_radio_state", return_value=(False, "ERR:ACCESS_DeniedByUser")):
        res = ToggleBluetoothTool().execute(enable=True)
        assert res.success is False
        assert res.execution_status == ExecutionStatus.FAILED


# =====================================================================
# B. Android Platform Adapter
# =====================================================================
def test_android_adapter_fails_when_adb_unavailable():
    adapter = AndroidPlatformAdapter()
    with patch("app.platform.adb_bridge.adb_bridge") as mock_adb:
        mock_adb.is_available = False
        assert adapter.launch_camera() is False
        assert adapter.launch_gallery() is False
        assert adapter.dial_phone("+1234567890") is False
        assert "UNSUPPORTED" in (adapter.last_error or "")


def test_android_adapter_fails_when_no_device_connected():
    adapter = AndroidPlatformAdapter()
    with patch("app.platform.adb_bridge.adb_bridge") as mock_adb:
        mock_adb.is_available = True
        mock_adb.detect_connected_devices.return_value = []
        assert adapter.launch_camera() is False
        assert "DEVICE_UNAVAILABLE" in (adapter.last_error or "")


def test_android_adapter_uses_real_adb_when_device_connected():
    adapter = AndroidPlatformAdapter()
    with patch("app.platform.adb_bridge.adb_bridge") as mock_adb:
        mock_adb.is_available = True
        mock_adb.detect_connected_devices.return_value = [{"serial": "emulator-5554", "model": "Pixel 8"}]
        mock_adb.launch_camera.return_value = True
        mock_adb.dial_phone.return_value = True
        assert adapter.launch_camera(mode="photo") is True
        assert adapter.dial_phone("+15551234567") is True


# =====================================================================
# C. Speaker Verification Security
# =====================================================================
def test_identity_verify_speaker_never_fabricates_auth():
    mgr = IdentityManager()
    res_empty = mgr.verify_speaker(b"")
    assert res_empty["verified"] is False
    assert res_empty["confidence"] == 0.0

    res_noise = mgr.verify_speaker(b"\x00\x01\x02\x03")
    assert res_noise["verified"] is False
    assert res_noise["status"] == "NOT_CONFIGURED"

    mgr._primary_user.voiceprint_enrolled = True
    res_uninstalled = mgr.verify_speaker(b"\x00\x01\x02\x03")
    assert res_uninstalled["verified"] is False
    assert res_uninstalled["status"] == "UNSUPPORTED"


# =====================================================================
# D. Music Playback & App Detection
# =====================================================================
def test_music_does_not_claim_spotify_when_absent(monkeypatch):
    monkeypatch.setattr(MusicManager, "is_spotify_installed", classmethod(lambda cls: False))
    apps = MusicManager.get_available_music_apps()
    assert "Spotify" not in apps
    assert "YouTube" in apps


def test_music_playback_not_marked_verified_when_no_audio(monkeypatch):
    monkeypatch.setattr("app.tools.music.is_system_audio_rendering", lambda: False)
    res = MusicManager.play_track("Believer", "YouTube")
    assert res.success is True
    assert res.data["verified"] is False
    assert res.execution_status != ExecutionStatus.VERIFIED


# =====================================================================
# E. Browser Launch Verification & Deduplication
# =====================================================================
def test_browser_invalid_url_and_worker_exception():
    _RECENT_LAUNCHES.clear()
    ok, status, err = launch_browser_url_verified("")
    assert ok is False
    assert status == ExecutionStatus.FAILED

    with patch("os.startfile", side_effect=OSError("Shell failed")), \
         patch("webbrowser.open", return_value=False):
        ok2, status2, err2 = launch_browser_url_verified("https://example-fail.test")
        assert ok2 is False
        assert status2 == ExecutionStatus.FAILED


def test_browser_duplicate_suppression():
    _RECENT_LAUNCHES.clear()
    with patch("os.startfile", return_value=None):
        ok1, st1, _ = launch_browser_url_verified("https://dup-test.example.com")
        ok2, st2, _ = launch_browser_url_verified("https://dup-test.example.com")
        assert ok1 is True and st1 == ExecutionStatus.STARTED
        assert ok2 is True and st2 == ExecutionStatus.ACCEPTED


# =====================================================================
# F. Media Controls Platform & Error Propagation
# =====================================================================
def test_media_controls_unsupported_on_linux(monkeypatch):
    monkeypatch.setattr(sys, "platform", "linux")
    res = PauseMusicTool().execute()
    assert res.success is False
    assert res.execution_status == ExecutionStatus.UNSUPPORTED


def test_media_controls_propagate_exception():
    with patch("app.tools.media._send_media_key", return_value=(False, "keybd_event failed")):
        res = SkipMusicTrackTool().execute()
        assert res.success is False
        assert res.execution_status == ExecutionStatus.FAILED


# =====================================================================
# G. Contacts & WhatsApp Message Encoding
# =====================================================================
def test_whatsapp_message_includes_encoded_text_and_never_claims_sent():
    _RECENT_LAUNCHES.clear()
    with get_db_context() as db:
        if not db.query(Contact).filter(Contact.name == "PhaseOne Contact").first():
            db.add(Contact(name="PhaseOne Contact", phone="+91 99887 76655"))
            db.commit()

    with patch("app.tools.contacts.launch_browser_url_verified", return_value=(True, ExecutionStatus.STARTED, None)) as mock_launch:
        res = MessageContactTool().execute(contact_name="PhaseOne Contact", message_text="Hello & welcome! 🚀")
        assert res.success is True
        assert res.execution_status == ExecutionStatus.STARTED
        assert res.data["sent"] is False
        called_url = mock_launch.call_args[0][0]
        assert "919988776655" in called_url
        assert "text=Hello%20%26%20welcome%21%20%F0%9F%9A%80" in called_url


def test_call_contact_rejects_invalid_phone_and_propagates_os_error():
    with get_db_context() as db:
        if not db.query(Contact).filter(Contact.name == "Bad Phone").first():
            db.add(Contact(name="Bad Phone", phone="123"))
            db.commit()

    res_bad = CallContactTool().execute(contact_name="Bad Phone")
    assert res_bad.success is False
    assert res_bad.error == "INVALID_PHONE_NUMBER"

    with get_db_context() as db:
        if not db.query(Contact).filter(Contact.name == "Good Phone").first():
            db.add(Contact(name="Good Phone", phone="+91 98765 00000"))
            db.commit()

    with patch("os.startfile", side_effect=OSError("No tel handler")):
        res_err = CallContactTool().execute(contact_name="Good Phone")
        assert res_err.success is False
        assert res_err.execution_status == ExecutionStatus.FAILED


# =====================================================================
# H. Log Cleanup Retention & Partial Failure
# =====================================================================
def test_clean_logs_respects_retain_days_and_reports_partial_failure(tmp_path, monkeypatch):
    log_dir = tmp_path / "logs"
    log_dir.mkdir()
    active = log_dir / "dadus.log"
    active.write_text("active")
    recent = log_dir / "recent.log"
    recent.write_text("recent")
    old = log_dir / "old.log"
    old.write_text("old")
    old_ts = time.time() - (10 * 86400)
    os.utime(old, (old_ts, old_ts))

    monkeypatch.setattr(settings, "LOG_FILE", str(active))
    res = CleanLogsTool().execute(retain_days=3)
    assert res.success is True
    assert res.execution_status == ExecutionStatus.VERIFIED
    assert not old.exists()
    assert recent.exists()
    assert active.exists()

    # Simulate unlink permission error on remaining file
    with patch.object(Path, "unlink", side_effect=PermissionError("Locked")):
        res_fail = CleanLogsTool().execute(retain_days=0)
        assert res_fail.success is False
        assert res_fail.execution_status == ExecutionStatus.FAILED
        assert res_fail.data["verified"] is False
        assert res_fail.data["failed_count"] >= 1


# =====================================================================
# I. Hotkey & Notification Failure Reporting
# =====================================================================
def test_hotkey_reports_registration_failure():
    listener = GlobalHotkeyListener(key="K")
    with patch("ctypes.windll.user32.RegisterHotKey", return_value=0):
        ok = listener.start(lambda: None, timeout=1.0)
        assert ok is False
        assert listener.is_registered is False
        assert listener.last_error is not None


def test_desktop_notification_reports_failure_when_sync():
    with patch("subprocess.run", side_effect=OSError("PowerShell missing")):
        ok = show_desktop_notification("Title", "Body", async_mode=False)
        assert ok is False
        assert "PowerShell missing" in (get_last_notification_error() or "")
