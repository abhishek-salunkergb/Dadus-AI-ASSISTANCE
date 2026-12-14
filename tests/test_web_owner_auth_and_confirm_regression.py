"""Regression tests for Web UI .hub_secret owner authorization and POST /api/confirm scoping."""
import time
from unittest.mock import patch

from fastapi.testclient import TestClient

from app.api.server import app
from app.devices.device_manager import DeviceCapability, DeviceManager, DeviceType, device_manager
from app.security.confirmations import confirmation_manager
from app.tools.base import ExecutionStatus, ToolResult
from app.tools.registry import tool_registry


def _hub_headers() -> dict:
    return {"Authorization": f"Bearer {device_manager.get_or_create_hub_secret()}"}


def _enroll_web_owner(client: TestClient, name: str = "Web Workstation", caps=None) -> tuple[str, dict]:
    secret = device_manager.get_or_create_hub_secret()
    payload = {
        "device_name": name,
        "device_type": "web_client",
        "owner_token": secret,
        "role": "owner",
        "capabilities": caps if caps is not None else ["audio_playback", "system_notifications"],
    }
    res = client.post("/api/devices/auto-enroll", json=payload)
    assert res.status_code == 200, res.text
    data = res.json()
    return data["device_id"], {"Authorization": f"Bearer {data['auth_token']}"}


def _enroll_companion(client: TestClient, name: str = "Companion Client", device_type: str = "android_mobile", caps=None):
    code_res = client.post(
        "/api/devices/pairing-code",
        json={"ttl_seconds": 300, "role": "companion"},
        headers=_hub_headers(),
    )
    assert code_res.status_code == 200
    payload = {
        "device_name": name,
        "device_type": device_type,
        "pairing_code": code_res.json()["pairing_code"],
        "role": "owner",  # Attempted client-side role escalation must be ignored
        "capabilities": caps if caps is not None else ["audio_playback", "local_app_execution", "screen_capture"],
    }
    res = client.post("/api/devices/auto-enroll", json=payload)
    assert res.status_code == 200, res.text
    data = res.json()
    return data["device_id"], {"Authorization": f"Bearer {data['auth_token']}"}, data


def test_hub_secret_web_owner_enrollment_grants_desktop_capabilities():
    """A web_client authenticated with .hub_secret receives desktop owner capabilities even with partial client hints."""
    with TestClient(app) as client:
        dev_id, _ = _enroll_web_owner(
            client,
            name="Primary Browser",
            caps=["audio_playback", "system_notifications"],
        )
        dev = device_manager.get_device(dev_id)
        assert dev is not None
        assert dev.role == "owner"
        expected = {
            DeviceCapability.AUDIO_PLAYBACK,
            DeviceCapability.MICROPHONE,
            DeviceCapability.SCREEN_CAPTURE,
            DeviceCapability.LOCAL_APP_EXECUTION,
            DeviceCapability.HARDWARE_MEDIA_KEYS,
            DeviceCapability.SYSTEM_NOTIFICATIONS,
        }
        assert expected.issubset(set(dev.capabilities))


def test_hub_secret_web_owner_app_screenshot_and_media_authorization():
    """Enrolled .hub_secret Web UI owner can execute open_app, close_app, take_screenshot, and media tools via ToolRegistry."""
    with TestClient(app) as client:
        dev_id, web_hdr = _enroll_web_owner(client)

        open_tool = tool_registry.get_tool("open_app")
        close_tool = tool_registry.get_tool("close_app")
        shot_tool = tool_registry.get_tool("take_screenshot")
        pause_tool = tool_registry.get_tool("pause_music")
        resume_tool = tool_registry.get_tool("resume_music")
        skip_tool = tool_registry.get_tool("skip_music_track")

        with patch.object(
            open_tool, "execute", return_value=ToolResult(tool_name="open_app", success=True, execution_status=ExecutionStatus.VERIFIED, message="Opened Notepad.")
        ), patch.object(
            close_tool, "execute", return_value=ToolResult(tool_name="close_app", success=True, execution_status=ExecutionStatus.VERIFIED, message="Closed Notepad.")
        ), patch.object(
            shot_tool, "execute", return_value=ToolResult(tool_name="take_screenshot", success=True, execution_status=ExecutionStatus.VERIFIED, message="Captured screen.")
        ), patch.object(
            pause_tool, "execute", return_value=ToolResult(tool_name="pause_music", success=True, execution_status=ExecutionStatus.EXECUTED, message="Paused media.")
        ), patch.object(
            resume_tool, "execute", return_value=ToolResult(tool_name="resume_music", success=True, execution_status=ExecutionStatus.EXECUTED, message="Resumed media.")
        ), patch.object(
            skip_tool, "execute", return_value=ToolResult(tool_name="skip_music_track", success=True, execution_status=ExecutionStatus.EXECUTED, message="Skipped track.")
        ):
            r_open = client.post(
                "/api/chat",
                json={"message": "Open notepad", "session_id": "web_owner_tools", "speak_response": False},
                headers=web_hdr,
            )
            assert r_open.status_code == 200
            assert r_open.json()["tool_called"] == "open_app"
            assert r_open.json()["execution_status"] in ("EXECUTED", "VERIFIED")

            for t_name in ("take_screenshot", "pause_music", "resume_music", "skip_music_track"):
                res = tool_registry.execute_tool(t_name, {}, session_id="web_owner_tools", device_id=dev_id)
                assert res.success is True, f"{t_name} failed: {res.message}"

            r_close = client.post(
                "/api/chat",
                json={"message": "Close notepad", "session_id": "web_owner_tools", "speak_response": False},
                headers=web_hdr,
            )
            assert r_close.status_code == 200
            assert r_close.json()["tool_called"] == "close_app"
            assert r_close.json()["execution_status"] in ("EXECUTED", "VERIFIED")


def test_companion_remains_restricted_and_unauthorized_escalation_fails():
    """Companion pairing ignores client role/capability escalation and rogue/invalid credentials fail closed."""
    with TestClient(app) as client:
        comp_id, comp_hdr, comp_data = _enroll_companion(client, name="Browser Companion", device_type="web_client")
        assert comp_data["role"] == "companion"
        assert "local_app_execution" not in comp_data["capabilities"]
        assert "screen_capture" not in comp_data["capabilities"]

        # Companion cannot execute desktop or owner-only tools
        for tool_name, args in [
            ("open_app", {"app_name": "notepad"}),
            ("close_app", {"app_name": "notepad"}),
            ("take_screenshot", {}),
            ("delete_file_or_folder", {"path": "tmp.log"}),
            ("lock_device", {}),
        ]:
            res = tool_registry.execute_tool(tool_name, args, session_id=f"device_{comp_id}", device_id=comp_id)
            assert res.success is False
            assert res.execution_status == ExecutionStatus.BLOCKED
            assert res.error == "DEVICE_UNAUTHORIZED"

        # Invalid owner_token rejected with 401
        bad_owner = client.post(
            "/api/devices/auto-enroll",
            json={
                "device_name": "Attacker Browser",
                "device_type": "web_client",
                "owner_token": "not-the-real-hub-secret",
                "role": "owner",
            },
        )
        assert bad_owner.status_code == 401

        # Missing auth & pairing_code with role="owner" rejected with 401
        spoof_role = client.post(
            "/api/devices/auto-enroll",
            json={
                "device_name": "Spoofed Owner",
                "device_type": "web_client",
                "role": "owner",
            },
        )
        assert spoof_role.status_code == 401

        # Unregistered rogue device ID blocked at ToolRegistry
        rogue_res = tool_registry.execute_tool("open_app", {"app_name": "notepad"}, device_id="dev_rogue_999")
        assert rogue_res.success is False
        assert rogue_res.execution_status == ExecutionStatus.BLOCKED
        assert rogue_res.error == "DEVICE_UNAUTHORIZED"

        # Companion cannot hit owner-only REST route
        assert client.get("/api/logs", headers=comp_hdr).status_code == 403


def test_web_owner_confirm_approve_reject_expired_and_duplicate():
    """Enrolled .hub_secret Web UI owner can approve, reject, and hits 400/409 on expired/duplicate confirmations."""
    with TestClient(app) as client:
        _, web_hdr = _enroll_web_owner(client, name="Confirm Browser")

        # 1. Create a reminder, trigger delete confirmation, inspect /api/status, approve once, replay once
        r_cre = client.post(
            "/api/chat",
            json={"message": "Remind me at 9pm to verify fix", "session_id": "conf_ok_sess", "speak_response": False},
            headers=web_hdr,
        )
        assert r_cre.status_code == 200
        assert r_cre.json()["tool_called"] == "create_reminder"

        r_del = client.post(
            "/api/chat",
            json={"message": "Delete reminder verify fix", "session_id": "conf_ok_sess", "speak_response": False},
            headers=web_hdr,
        )
        assert r_del.status_code == 200
        assert r_del.json()["needs_confirmation"] is True
        cid = r_del.json()["confirmation_id"]

        st_before = client.get("/api/status?session_id=conf_ok_sess", headers=web_hdr)
        assert st_before.status_code == 200
        assert st_before.json()["pending_confirmation"] is True

        c_approve = client.post(
            "/api/confirm",
            json={"confirmation_id": cid, "confirmed": True, "session_id": "conf_ok_sess"},
            headers=web_hdr,
        )
        assert c_approve.status_code == 200, c_approve.text
        assert c_approve.json()["success"] is True
        assert c_approve.json()["status"] == "confirmed"
        assert c_approve.json()["execution_status"] == "VERIFIED"

        st_after = client.get("/api/status?session_id=conf_ok_sess", headers=web_hdr)
        assert st_after.status_code == 200
        assert st_after.json()["pending_confirmation"] is False

        # Duplicate replay -> 409 Conflict
        c_dup = client.post(
            "/api/confirm",
            json={"confirmation_id": cid, "confirmed": True, "session_id": "conf_ok_sess"},
            headers=web_hdr,
        )
        assert c_dup.status_code == 409

        # 2. Rejection path does not execute underlying tool
        r_del2 = client.post(
            "/api/chat",
            json={"message": "delete file keep_me.log", "session_id": "conf_rej_sess", "speak_response": False},
            headers=web_hdr,
        )
        cid_rej = r_del2.json()["confirmation_id"]
        with patch("app.tools.files.send2trash") as mock_trash:
            c_rej = client.post(
                "/api/confirm",
                json={"confirmation_id": cid_rej, "confirmed": False, "session_id": "conf_rej_sess"},
                headers=web_hdr,
            )
            assert c_rej.status_code == 200
            assert c_rej.json()["status"] == "rejected"
            assert not mock_trash.called

        # Already-rejected replay -> 409 Conflict
        assert client.post(
            "/api/confirm",
            json={"confirmation_id": cid_rej, "confirmed": True, "session_id": "conf_rej_sess"},
            headers=web_hdr,
        ).status_code == 409

        # 3. Expired confirmation rejected with 400
        r_del3 = client.post(
            "/api/chat",
            json={"message": "delete file expire_me.log", "session_id": "conf_exp_sess", "speak_response": False},
            headers=web_hdr,
        )
        cid_exp = r_del3.json()["confirmation_id"]
        with confirmation_manager._lock:
            confirmation_manager._pending_actions[cid_exp].expires_at = time.time() - 5.0
        with patch("app.tools.files.send2trash") as mock_trash:
            c_exp = client.post(
                "/api/confirm",
                json={"confirmation_id": cid_exp, "confirmed": True, "session_id": "conf_exp_sess"},
                headers=web_hdr,
            )
            assert c_exp.status_code == 400
            assert not mock_trash.called


def test_cross_device_confirmation_rejected_even_between_owner_devices():
    """Another device (even with role='owner' or host secret) cannot approve/reject a different dev_...'s action."""
    with TestClient(app) as client:
        _, web_owner_1_hdr = _enroll_web_owner(client, name="Owner Browser 1")
        _, web_owner_2_hdr = _enroll_web_owner(client, name="Owner Browser 2")
        comp_id, comp_hdr, _ = _enroll_companion(client, name="Companion Phone")

        # Owner Browser 1 creates confirmation in shared session name
        r_req = client.post(
            "/api/chat",
            json={"message": "delete file isolated_owner.log", "session_id": "cross_owner_sess", "speak_response": False},
            headers=web_owner_1_hdr,
        )
        assert r_req.status_code == 200
        cid = r_req.json()["confirmation_id"]

        # Owner Browser 2 (also role="owner") CANNOT approve Owner Browser 1's confirmation
        c_other_owner = client.post(
            "/api/confirm",
            json={"confirmation_id": cid, "confirmed": True, "session_id": "cross_owner_sess"},
            headers=web_owner_2_hdr,
        )
        assert c_other_owner.status_code == 400

        # Host hub secret CANNOT silently steal/approve dev_owner_1's confirmation either
        c_host = client.post(
            "/api/confirm",
            json={"confirmation_id": cid, "confirmed": True, "session_id": "cross_owner_sess"},
            headers=_hub_headers(),
        )
        assert c_host.status_code == 400

        # Companion CANNOT approve Owner Browser 1's confirmation
        c_comp = client.post(
            "/api/confirm",
            json={"confirmation_id": cid, "confirmed": True, "session_id": "cross_owner_sess"},
            headers=comp_hdr,
        )
        assert c_comp.status_code in (400, 403)

        # Action remains pending for rightful Owner Browser 1
        assert confirmation_manager.get_action(cid, session_id="cross_owner_sess", device_id=None) is None
        with patch("app.tools.files.send2trash") as mock_trash:
            c_rightful = client.post(
                "/api/confirm",
                json={"confirmation_id": cid, "confirmed": False, "session_id": "cross_owner_sess"},
                headers=web_owner_1_hdr,
            )
            assert c_rightful.status_code == 200
            assert not mock_trash.called

        # Companion action isolation verification
        r_comp = client.post(
            "/api/chat",
            json={"message": "send email to alice@example.com subject Test body Hi", "session_id": f"device_{comp_id}", "speak_response": False},
            headers=comp_hdr,
        )
        if r_comp.json().get("needs_confirmation"):
            comp_cid = r_comp.json()["confirmation_id"]
            assert client.post(
                "/api/confirm",
                json={"confirmation_id": comp_cid, "confirmed": True, "session_id": f"device_{comp_id}"},
                headers=web_owner_1_hdr,
            ).status_code == 400


def test_hub_secret_web_owner_still_enforces_financial_guard_and_gateway():
    """Authenticated .hub_secret Web UI owner remains strictly subject to the permanent financial prohibition."""
    with TestClient(app) as client:
        dev_id, web_hdr = _enroll_web_owner(client, name="Financial Guard Browser")

        r_fin = client.post(
            "/api/chat",
            json={"message": "Transfer 5000 rupees via UPI to Rahul", "session_id": "fin_web_sess", "speak_response": False},
            headers=web_hdr,
        )
        assert r_fin.status_code == 200
        assert r_fin.json()["execution_status"] == "BLOCKED"

        direct_fin = tool_registry.execute_tool(
            "open_browser",
            {"url": "https://paytm.com/upi-transfer"},
            user_input="paytm upi",
            session_id="fin_web_sess",
            device_id=dev_id,
        )
        assert direct_fin.success is False
        assert direct_fin.execution_status == ExecutionStatus.BLOCKED
        assert direct_fin.error == "FINANCIAL_ACTION_PROHIBITED"
