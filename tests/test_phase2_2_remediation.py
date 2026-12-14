"""Phase 2.2 Comprehensive Security, Capability, Path, Browser & Durable Outbox Regression Suite."""
import json
import subprocess
import sys
from datetime import datetime, timedelta
from pathlib import Path
from unittest.mock import MagicMock, patch

import pytest
from fastapi.testclient import TestClient

from app.agent.agent import DadusAgent
from app.api.server import app
from app.config.settings import settings
from app.database.database import get_db_context
from app.database.models import Alarm, NotificationOutbox, PairedDevice, Reminder, WorkstationSnapshot
from app.devices.device_manager import (
    DeviceCapability,
    DeviceManager,
    DeviceType,
    PairingAuthError,
    apply_restrictive_file_acl,
    device_manager,
)
from app.mcp.server import mcp_server
from app.productivity.alarm_daemon import AlarmDaemon
from app.productivity.reminder_daemon import ReminderDaemon
from app.security.crypto import _get_or_create_local_key
from app.security.permissions import PermissionLevel, SecurityInspector, is_protected_deletion_path
from app.tools.base import ExecutionStatus
from app.tools.files import DeleteFileOrFolderTool
from app.tools.gmail import DraftEmailTool, GmailClient, OpenEmailThreadTool, OpenGmailTool
from app.tools.projects import FindProjectAndOpenTool, OpenProjectGitHubTool
from app.tools.registry import tool_registry
from app.tools.system import TakeScreenshotTool
from app.tools.workstation import RestoreWorkstationStateTool


def _owner_headers():
    return {"Authorization": f"Bearer {device_manager.get_or_create_hub_secret()}"}


def _pair_companion(client: TestClient, name: str = "P22 Companion", caps=None):
    code_res = client.post(
        "/api/devices/pairing-code",
        json={"ttl_seconds": 300, "role": "companion"},
        headers=_owner_headers(),
    )
    assert code_res.status_code == 200
    payload = {
        "device_name": name,
        "device_type": "web_client" if caps is not None else "android_mobile",
        "pairing_code": code_res.json()["pairing_code"],
    }
    if caps is not None:
        payload["capabilities"] = caps
    enr = client.post("/api/devices/auto-enroll", json=payload)
    assert enr.status_code == 200
    d = enr.json()
    return d["device_id"], d["auth_token"]


# ==============================================================================
# A. Secret File ACL Hardening & Non-Silent Error Handling
# ==============================================================================
def test_hub_secret_hardens_existing_file_acl_and_preserves_secret(tmp_path, monkeypatch):
    monkeypatch.setattr(settings, "DATA_DIR", tmp_path)
    secret_file = tmp_path / ".hub_secret"
    existing_val = "existing_super_secret_hub_token_value_123456"
    secret_file.write_text(existing_val, encoding="utf-8")

    dm = DeviceManager()
    dm_module = sys.modules["app.devices.device_manager"]
    with patch.object(dm_module, "apply_restrictive_file_acl") as mock_acl:
        loaded = dm.get_or_create_hub_secret()
        assert loaded == existing_val
        mock_acl.assert_called_once_with(secret_file)


def test_apply_restrictive_file_acl_raises_on_icacls_failure_and_applies_real_windows_acl(tmp_path, monkeypatch):
    target = tmp_path / "test_secret.txt"
    target.write_text("secret_value_at_least_32_characters_long", encoding="utf-8")

    # Failure from icacls must raise PermissionError (never silently ignored)
    fake_fail = subprocess.CompletedProcess(args=["icacls"], returncode=5, stdout="", stderr="Access is denied.")
    with patch("subprocess.run", return_value=fake_fail):
        with pytest.raises(PermissionError):
            apply_restrictive_file_acl(target)

    # Real Windows icacls execution must strip BUILTIN\Users / Authenticated Users inheritance
    apply_restrictive_file_acl(target)
    icacls_out = subprocess.check_output(["icacls", str(target)], text=True)
    assert "BUILTIN\\Users" not in icacls_out
    assert "Authenticated Users" not in icacls_out

    # .secret_key also enforces ACL on existing key files
    monkeypatch.setattr(settings, "DATA_DIR", tmp_path)
    skey = tmp_path / ".secret_key"
    skey.write_bytes(b"a" * 44)
    with patch("subprocess.run", return_value=fake_fail):
        with pytest.raises(PermissionError):
            _get_or_create_local_key()


# ==============================================================================
# B. Central Device Capability Enforcement & Identity Anti-Spoofing
# ==============================================================================
def test_device_capability_and_identity_spoofing_enforced_across_registry_api_and_mcp():
    with TestClient(app) as client:
        # Web client has only AUDIO_PLAYBACK & SYSTEM_NOTIFICATIONS (no SCREEN_CAPTURE or LOCAL_APP_EXECUTION)
        dev_id, token = _pair_companion(client, "Web Companion", caps=["audio_playback"])
        comp_headers = {"Authorization": f"Bearer {token}", "X-Device-ID": dev_id}

        # 1. Central ToolRegistry rejects unauthorized companion tool & unknown/revoked devices
        res_cap = tool_registry.execute_tool("take_screenshot", {}, device_id=dev_id)
        assert res_cap.success is False
        assert res_cap.error == "DEVICE_UNAUTHORIZED"

        res_unk = tool_registry.execute_tool("get_current_time", {}, device_id="dev_nonexistent_spoof")
        assert res_unk.success is False
        assert res_unk.error == "DEVICE_UNAUTHORIZED"

        # 2. /api/chat ignores spoofed body device_id="host_windows_pc" and enforces companion capability
        with patch("PIL.ImageGrab.grab") as mock_grab:
            chat_res = client.post(
                "/api/chat",
                json={"message": "Take a screenshot", "device_id": "host_windows_pc", "speak_response": False},
                headers=comp_headers,
            )
            assert chat_res.status_code == 200
            assert chat_res.json()["tool_result"]["error"] == "DEVICE_UNAUTHORIZED"
            assert not mock_grab.called

        # 3. Spoofed X-Device-ID header with companion Bearer fails auth (401)
        spoof_hdr = client.post(
            "/api/chat",
            json={"message": "What time is it?", "speak_response": False},
            headers={"Authorization": f"Bearer {token}", "X-Device-ID": "host_windows_pc"},
        )
        assert spoof_hdr.status_code == 401

        # 4. MCP ignores untrusted params["device_id"] spoofing when authenticated_device_id is given
        mcp_res = mcp_server.handle_request(
            {
                "jsonrpc": "2.0",
                "id": 99,
                "method": "tools/call",
                "params": {"name": "take_screenshot", "arguments": {}, "device_id": "host_windows_pc"},
            },
            authenticated_device_id=dev_id,
        )
        assert mcp_res["result"]["isError"] is True
        assert "not authorized" in mcp_res["result"]["content"][0]["text"].lower()


# ==============================================================================
# C. Complete Affected-Route RBAC (Owner vs Companion vs Revoked vs Unauth)
# ==============================================================================
def test_complete_affected_route_rbac():
    with TestClient(app) as client:
        dev_id, token = _pair_companion(client, "Mobile Companion")
        comp_hdr = {"Authorization": f"Bearer {token}", "X-Device-ID": dev_id}
        own_hdr = _owner_headers()

        # Companion MUST be denied (403) on all host-control and sensitive routes
        owner_only_checks = [
            ("POST", "/api/apps/open", {"app_name": "Notepad"}),
            ("POST", "/api/workstation/save", {"name": "comp_try"}),
            ("POST", "/api/workstation/restore", {"name": "latest"}),
            ("GET", "/api/workstation/snapshots", None),
            ("POST", "/api/voice/state", {"state": "listening"}),
            ("POST", "/api/voice/trigger", {"command": "hello"}),
            ("GET", "/api/gmail/insights", None),
            ("GET", "/api/logs", None),
            ("DELETE", "/api/tasks/1", None),
            ("DELETE", "/api/memory/test_key", None),
            ("POST", "/api/devices/pairing-code", {"ttl_seconds": 60}),
            ("POST", "/api/devices/sync-attached", None),
        ]
        for method, path, body in owner_only_checks:
            # Unauthenticated -> 401
            r_unauth = client.request(method, path, json=body)
            assert r_unauth.status_code == 401, f"Unauth failed on {method} {path}"

            # Invalid token -> 401
            r_bad = client.request(method, path, json=body, headers={"Authorization": "Bearer invalid_tok"})
            assert r_bad.status_code == 401, f"Invalid token failed on {method} {path}"

            # Companion token -> 403
            r_comp = client.request(method, path, json=body, headers=comp_hdr)
            assert r_comp.status_code == 403, f"Companion RBAC bypass on {method} {path}: {r_comp.status_code}"

        # Companion functionality preserved on allowed routes
        assert client.get("/api/tasks", headers=comp_hdr).status_code == 200
        assert client.post("/api/tasks", json={"title": "Companion Task"}, headers=comp_hdr).status_code == 200
        assert client.get("/api/voice/state", headers=comp_hdr).status_code == 200

        # Owner succeeds on protected admin/host routes
        assert client.get("/api/logs", headers=own_hdr).status_code == 200
        assert client.get("/api/workstation/snapshots", headers=own_hdr).status_code == 200
        assert client.post("/api/voice/state", json={"state": "idle"}, headers=own_hdr).status_code == 200


# ==============================================================================
# D. Subprocess Safety (No shell=True)
# ==============================================================================
def test_projects_and_workstation_launch_without_shell_true(tmp_path):
    inj_dir = tmp_path / "proj & calc"
    inj_dir.mkdir()
    with get_db_context() as db:
        db.add(WorkstationSnapshot(
            name="shell_safety_snap",
            snapshot_data_json=json.dumps({
                "preferred_editor": "Visual Studio Code",
                "projects": [{"name": "proj & calc", "path": str(inj_dir)}],
                "running_apps": [],
            }),
        ))

    with patch("app.tools.projects.AppDetector.find_app", return_value=None), \
         patch("app.tools.projects.shutil.which", return_value=None), \
         patch("subprocess.Popen") as mock_popen:
        mock_popen.return_value.poll.return_value = None

        res_ws = RestoreWorkstationStateTool().execute(name="shell_safety_snap")
        assert res_ws.success is True
        assert mock_popen.call_count == 1
        assert mock_popen.call_args.kwargs.get("shell") is False
        assert isinstance(mock_popen.call_args.args[0], list)

        mock_popen.reset_mock()
        with patch("app.tools.projects.locate_project_folder", return_value=inj_dir), \
             patch("app.tools.projects.focus_existing_app", return_value=False):
            res_proj = FindProjectAndOpenTool().execute(project_name="proj & calc", editor="Visual Studio Code")
            assert res_proj.success is True
            assert mock_popen.call_count == 1
            assert mock_popen.call_args.kwargs.get("shell") is False
            assert isinstance(mock_popen.call_args.args[0], list)


# ==============================================================================
# E. Path Security & Canonical Containment Checks
# ==============================================================================
def test_path_containment_and_protected_descendants(tmp_path):
    # Screenshot traversal rejected
    for bad_name in ["../outside.png", r"..\outside.png", "sub/shot.png", r"C:\temp\shot.png"]:
        res = TakeScreenshotTool().execute(filename=bad_name)
        assert res.success is False
        assert res.execution_status == ExecutionStatus.FAILED
        assert res.error == "INVALID_PATH"

    # /api/audio/{filename} rejects traversal
    with TestClient(app) as client:
        r_aud = client.get("/api/audio/..%5Cpermissions.json", headers=_owner_headers())
        assert r_aud.status_code in (400, 404)

    # SecurityInspector + DeleteFileOrFolderTool block forward-slash & protected descendants
    for dangerous_path in [
        "C:/Windows/System32/cmd.exe",
        r"c:\windows\win.ini",
        "C:/Program Files/SomeApp/app.exe",
        r"C:\Program Files (x86)\Test",
        "C:\\",
        str(Path.home()),
    ]:
        lvl, _ = SecurityInspector.evaluate_tool_permission("delete_file_or_folder", PermissionLevel.CONFIRMATION_REQUIRED, {"path": dangerous_path})
        assert lvl == PermissionLevel.RESTRICTED, f"Failed RESTRICTED check for {dangerous_path}"
        ok_prot, _ = is_protected_deletion_path(dangerous_path)
        assert ok_prot is True
        del_res = DeleteFileOrFolderTool().execute(path=dangerous_path)
        assert del_res.success is False
        assert del_res.error == "PERMISSION_DENIED"


# ==============================================================================
# F. False Browser Launch Success Eliminated
# ==============================================================================
def test_browser_launch_false_and_exception_never_report_success(tmp_path):
    with patch("app.tools.gmail.launch_browser_url", return_value=False):
        r1 = OpenGmailTool().execute()
        assert r1.success is False
        assert r1.execution_status == ExecutionStatus.FAILED

        r2 = OpenEmailThreadTool().execute(thread_id="t_123")
        assert r2.success is False
        assert r2.execution_status == ExecutionStatus.FAILED

        with patch.object(GmailClient, "is_connected", return_value=False):
            r3 = DraftEmailTool().execute(to="a@b.com", subject="Hi", body="Test")
            assert r3.success is False
            assert r3.execution_status == ExecutionStatus.FAILED

    with patch("app.tools.gmail.launch_browser_url", side_effect=RuntimeError("Browser crashed")):
        assert OpenGmailTool().execute().success is False
        assert OpenEmailThreadTool().execute(thread_id="t_123").success is False

    # Authenticated Gmail API draft remains independent of browser launch
    with patch.object(GmailClient, "is_connected", return_value=True), \
         patch.object(GmailClient, "get_token", return_value="tok_valid"), \
         patch("app.tools.gmail.requests.post") as mock_post:
        mock_post.return_value = MagicMock(status_code=201, json=lambda: {"id": "draft_99"})
        r_api = DraftEmailTool().execute(to="a@b.com", subject="Sub", body="Body")
        assert r_api.success is True
        assert r_api.data["draft_id"] == "draft_99"

    # OpenProjectGitHubTool routes through launch_browser_url_verified and handles False/exception cleanly
    with patch("app.tools.browser.os.startfile", side_effect=OSError("no shell")), \
         patch("app.tools.browser.webbrowser.open", return_value=False):
        r_gh = OpenProjectGitHubTool().execute(project_name="Dadus AI Agent")
        assert r_gh.success is False
        assert r_gh.execution_status == ExecutionStatus.FAILED

    with patch("app.tools.browser.os.startfile", side_effect=OSError("no shell")), \
         patch("app.tools.browser.webbrowser.open", side_effect=OSError("No browser")):
        assert OpenProjectGitHubTool().execute(project_name="Dadus AI Agent").success is False


# ==============================================================================
# G. Persistent Outbox Delivery, Independent Channel Retry & Restart Recovery
# ==============================================================================
def test_reminder_outbox_survives_toast_failure_and_recovers_after_restart_without_duplicate():
    past = datetime.now() - timedelta(minutes=1)
    with get_db_context() as db:
        r = Reminder(title="Take medication", target_time=past, status="pending", recurrence="none")
        db.add(r)
        db.flush()
        rem_id = r.id

    # Attempt 1: TTS succeeds, desktop toast fails -> outbox stays pending (never lost!)
    daemon1 = ReminderDaemon()
    rem_module = sys.modules["app.productivity.reminder_daemon"]
    with patch("app.system.notifications.show_desktop_notification", return_value=False) as mock_toast1, \
         patch.object(rem_module, "get_tts_provider") as mock_tts1:
        daemon1._check_due_reminders()
        mock_tts1.return_value.speak.assert_called_once()
        mock_toast1.assert_called_once()

    with get_db_context() as db:
        rem_row = db.query(Reminder).filter(Reminder.id == rem_id).first()
        assert rem_row.status == "completed"
        outbox = db.query(NotificationOutbox).filter(NotificationOutbox.source_id == rem_id).all()
        assert len(outbox) == 1
        assert outbox[0].status == "pending"
        assert outbox[0].tts_delivered is True
        assert outbox[0].toast_delivered is False
        assert outbox[0].attempt_count == 1
        # Make retry eligible immediately to simulate restart after backoff window
        outbox[0].next_retry_at = datetime.utcnow() - timedelta(seconds=1)

    # Simulated restart: fresh ReminderDaemon picks up pending outbox without re-running TTS or creating duplicates
    daemon2 = ReminderDaemon()
    with patch("app.system.notifications.show_desktop_notification", return_value=True) as mock_toast2, \
         patch.object(rem_module, "get_tts_provider") as mock_tts2:
        daemon2._check_due_reminders()
        mock_toast2.assert_called_once()
        assert not mock_tts2.return_value.speak.called

    with get_db_context() as db:
        outbox = db.query(NotificationOutbox).filter(NotificationOutbox.source_id == rem_id).all()
        assert len(outbox) == 1
        assert outbox[0].status == "delivered"
        assert outbox[0].tts_delivered is True
        assert outbox[0].toast_delivered is True


def test_alarm_outbox_recovers_after_tts_failure_without_duplicate_recurrence():
    past = datetime.now() - timedelta(minutes=1)
    with get_db_context() as db:
        a = Alarm(label="Morning Sync", target_time=past, status="scheduled", recurrence="daily")
        db.add(a)
        db.flush()
        alarm_id = a.id

    d1 = AlarmDaemon()
    failing_tts = MagicMock()
    failing_tts.speak.return_value = False
    with patch.object(d1, "_play_alarm_sound"), \
         patch("app.productivity.alarm_daemon.notifications.show_desktop_notification", return_value=True) as mock_toast1, \
         patch("app.productivity.alarm_daemon.get_tts_provider", return_value=failing_tts):
        d1._check_due_alarms()
        assert mock_toast1.call_count == 1

    with get_db_context() as db:
        out = db.query(NotificationOutbox).filter(NotificationOutbox.source_id == alarm_id).first()
        assert out is not None
        assert out.status == "pending"
        assert out.toast_delivered is True
        assert out.tts_delivered is False
        out.next_retry_at = datetime.utcnow() - timedelta(seconds=1)

    # Second run recovers TTS only without re-sending toast or duplicating tomorrow's alarm
    d2 = AlarmDaemon()
    ok_tts = MagicMock()
    ok_tts.speak.return_value = None
    with patch.object(d2, "_play_alarm_sound"), \
         patch("app.productivity.alarm_daemon.notifications.show_desktop_notification", return_value=True) as mock_toast2, \
         patch("app.productivity.alarm_daemon.get_tts_provider", return_value=ok_tts):
        d2._check_due_alarms()
        assert not mock_toast2.called
        ok_tts.speak.assert_called_once()

    with get_db_context() as db:
        out = db.query(NotificationOutbox).filter(NotificationOutbox.source_id == alarm_id).first()
        assert out.status == "delivered"
        scheduled_next = db.query(Alarm).filter(Alarm.label == "Morning Sync", Alarm.status == "scheduled").all()
        assert len(scheduled_next) == 1


# ==============================================================================
# H. Pairing Rate-Limit Persistence Across Restart
# ==============================================================================
def test_pairing_rate_limit_persists_across_device_manager_restart():
    dm1 = DeviceManager()
    ip = "10.99.88.77"
    for _ in range(5):
        with pytest.raises(PairingAuthError) as exc:
            dm1.auto_enroll_device("Brute", DeviceType.ANDROID_MOBILE, pairing_code="BADCODE1", ip_address=ip)
        assert exc.value.status_code == 401

    # Fresh instance simulating process restart must still enforce 429 lockout
    dm2 = DeviceManager()
    with pytest.raises(PairingAuthError) as exc_after_restart:
        dm2.auto_enroll_device("Brute", DeviceType.ANDROID_MOBILE, pairing_code="BADCODE1", ip_address=ip)
    assert exc_after_restart.value.status_code == 429
    assert exc_after_restart.value.code == "RATE_LIMITED"
