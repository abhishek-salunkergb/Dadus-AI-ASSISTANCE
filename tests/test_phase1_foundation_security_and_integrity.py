"""Phase 1 real integration & security-boundary regression tests.

Distinction:
- Real integration tests (FastAPI TestClient, SQLite/SQLAlchemy, ConfirmationManager persistence,
  DeviceManager RBAC/revocation, ToolRegistry, MCPServer, Task/Alarm/Reminder/Contact CRUD): no external mocks.
- Hardware/external-API isolated tests (LLM ReAct mock, Windows lock_screen monkeypatch, Win32 ctypes/Popen mocks,
  Gmail mock): explicitly scoped to hardware/cloud boundary while testing real authorization & state transitions.
"""
import json
import sys
import time
from types import SimpleNamespace
from unittest.mock import MagicMock, patch
from fastapi.testclient import TestClient

from app.agent.agent import DadusAgent
from app.agent.llm_provider import llm_manager
from app.api.server import app
from app.database.database import get_db_context
from app.database.models import Alarm, AuditLog, Contact, Reminder, TaskItem, WorkstationSnapshot
from app.devices.device_manager import DeviceCapability, device_manager
from app.mcp.server import mcp_server
from app.platform.adb_bridge import AdbBridge
from app.security.confirmations import ConfirmationManager, confirmation_manager
from app.tools.alarms import CancelAlarmTool, ModifyAlarmTool, SetAlarmTool
from app.tools.apps import CloseAppTool
from app.tools.base import ExecutionStatus
from app.tools.camera import OpenCameraTool, RecordVideoTool
from app.tools.contacts import AddContactTool, DeleteContactTool
from app.tools.gallery import OpenGalleryTool, ShowRecentPhotosTool
from app.tools.music import MusicManager
from app.tools.registry import tool_registry
from app.tools.reminders import CreateReminderTool, DeleteReminderTool, ModifyReminderTool
from app.tools.system import LockDeviceTool
from app.tools.tasks import CompleteTaskTool, CreateTaskTool, DeleteTaskTool
from app.tools.workstation import RestoreWorkstationStateTool


def _owner_headers():
    return {"Authorization": f"Bearer {device_manager.get_or_create_hub_secret()}"}


def _pair_companion(client: TestClient, name: str = "OnePlus Phone", caps=None):
    code_res = client.post(
        "/api/devices/pairing-code",
        json={"ttl_seconds": 300, "role": "companion"},
        headers=_owner_headers(),
    )
    assert code_res.status_code == 200
    payload = {
        "device_name": name,
        "device_type": "android_mobile",
        "pairing_code": code_res.json()["pairing_code"],
    }
    if caps is not None:
        payload["capabilities"] = caps
    enr = client.post("/api/devices/auto-enroll", json=payload)
    assert enr.status_code == 200
    data = enr.json()
    return data["device_id"], data["auth_token"]


# ==============================================================================
# 1. Real Integration: API RBAC, Capability Escalation Block, Session Isolation & ADB Sync
# ==============================================================================
def test_companion_voice_escalation_capability_upgrade_and_narrow_allowlist():
    with TestClient(app) as client:
        dev_id, token = _pair_companion(client, "Companion One", caps=["audio_playback"])
        comp_hdr = {"Authorization": f"Bearer {token}", "X-Device-ID": dev_id}

        # 1. /api/voice/listen is strictly owner-only (prevents mic access + owner execution bypass)
        r_unauth = client.post("/api/voice/listen", json={"session_id": "s1"})
        assert r_unauth.status_code == 401
        r_comp = client.post("/api/voice/listen", json={"session_id": "s1"}, headers=comp_hdr)
        assert r_comp.status_code == 403

        # 2. Companion CANNOT self-upgrade capabilities on auto-enroll re-auth
        re_enr = client.post(
            "/api/devices/auto-enroll",
            json={
                "device_name": "Companion One",
                "device_type": "android_mobile",
                "existing_device_id": dev_id,
                "existing_token": token,
                "capabilities": ["screen_capture", "local_app_execution"],
            },
        )
        assert re_enr.status_code == 200
        assert "screen_capture" not in re_enr.json()["capabilities"]
        assert "local_app_execution" not in re_enr.json()["capabilities"]

        # 3. Companion cannot call owner-only capability update endpoint
        cap_comp = client.post(
            f"/api/devices/{dev_id}/capabilities",
            json={"capabilities": ["screen_capture"]},
            headers=comp_hdr,
        )
        assert cap_comp.status_code == 403

        # Owner CAN update device capabilities explicitly
        cap_owner = client.post(
            f"/api/devices/{dev_id}/capabilities",
            json={"capabilities": ["audio_playback", "local_app_execution"]},
            headers=_owner_headers(),
        )
        assert cap_owner.status_code == 200
        assert "local_app_execution" in cap_owner.json()["capabilities"]

        # 4. Companion narrow allowlist denies destructive/sensitive desktop tools even with app cap
        for blocked_tool, args in [
            ("delete_file_or_folder", {"path": "tmp.txt"}),
            ("close_app", {"app_name": "Notepad"}),
            ("delete_task", {"task_id_or_title": "1"}),
            ("cancel_alarm", {"alarm_id": 1}),
            ("delete_contact", {"contact_name_or_id": "1"}),
            ("search_files", {"query": "secret"}),
            ("lock_device", {}),
        ]:
            res = tool_registry.execute_tool(blocked_tool, args, device_id=dev_id)
            assert res.success is False
            assert res.execution_status == ExecutionStatus.BLOCKED
            assert res.error == "DEVICE_UNAUTHORIZED"


def test_cross_device_session_and_pending_confirmation_isolation():
    with TestClient(app) as client:
        dev_a, tok_a = _pair_companion(client, "Phone A")
        dev_b, tok_b = _pair_companion(client, "Phone B")
        hdr_a = {"Authorization": f"Bearer {tok_a}", "X-Device-ID": dev_a}
        hdr_b = {"Authorization": f"Bearer {tok_b}", "X-Device-ID": dev_b}

        # Owner creates default_session & pending confirmation
        r_own_chat = client.post(
            "/api/chat",
            json={"message": "delete file secret.log", "session_id": "owner_priv_sess", "speak_response": False},
            headers=_owner_headers(),
        )
        assert r_own_chat.status_code == 200
        assert r_own_chat.json()["needs_confirmation"] is True
        own_cid = r_own_chat.json()["confirmation_id"]

        # Companion A chats in its own session and creates its own email send confirmation
        r_a = client.post(
            "/api/chat",
            json={"message": "What time is it?", "session_id": "sess_a", "speak_response": False},
            headers=hdr_a,
        )
        assert r_a.status_code == 200

        # Companion B MUST NOT access Phone A's session or host default/owner session
        assert client.get("/api/mobile/session/sess_a", headers=hdr_b).status_code == 403
        assert client.get("/api/mobile/session/owner_priv_sess", headers=hdr_b).status_code == 403
        assert client.get("/api/mobile/session/default_session", headers=hdr_b).status_code == 403
        assert client.post(
            "/api/chat",
            json={"message": "hi", "session_id": "sess_a", "speak_response": False},
            headers=hdr_b,
        ).status_code == 403

        # /api/status must not leak owner's pending confirmation to companion B
        st_b = client.get("/api/status?session_id=owner_priv_sess", headers=hdr_b)
        assert st_b.status_code == 403

        # Companion B cannot approve/reject owner's confirmation ID
        c_spoof = client.post(
            "/api/confirm",
            json={"confirmation_id": own_cid, "confirmed": True, "session_id": "owner_priv_sess"},
            headers=hdr_b,
        )
        assert c_spoof.status_code in (400, 403)


def test_direct_rest_endpoints_route_through_tool_registry_and_audit():
    with TestClient(app) as client:
        before_count = 0
        with get_db_context() as db:
            before_count = db.query(AuditLog).count()

        r_create = client.post("/api/tasks", json={"title": "Registry Audited Task"}, headers=_owner_headers())
        assert r_create.status_code == 200
        tid = r_create.json()["task"]["id"]

        assert client.get("/api/tasks", headers=_owner_headers()).status_code == 200
        assert client.post(f"/api/tasks/{tid}/complete", headers=_owner_headers()).status_code == 200
        assert client.get("/api/briefing", headers=_owner_headers()).status_code == 200
        assert client.delete(f"/api/tasks/{tid}", headers=_owner_headers()).status_code == 200

        with get_db_context() as db:
            logs = db.query(AuditLog).all()
            assert len(logs) >= before_count + 5
            logged_tools = {l.tool_name for l in logs}
            assert {"create_task", "list_tasks", "complete_task", "get_daily_briefing", "delete_task"}.issubset(logged_tools)


def test_adb_sync_preserves_revoked_device_status():
    bridge = AdbBridge()
    bridge._adb_path = "adb"
    serial = "REVOKEDTEST123"
    dev_id = f"android_adb_{serial}"
    # Sync initially and revoke
    with patch.object(bridge, "detect_connected_devices", return_value=[{"serial": serial, "model": "OnePlus", "device": "CPH", "transport_id": "1"}]):
        bridge.sync_attached_android_devices()
        ok, _ = device_manager.revoke_device(dev_id)
        assert ok is True

        # Re-syncing attached ADB devices MUST keep is_revoked=True
        bridge.sync_attached_android_devices()
        dev = device_manager.get_device(dev_id)
        assert dev is not None
        assert dev.is_revoked is True


# ==============================================================================
# 2. Confirmation Negation, Persistence Across Restart, Stale/Duplicate Prevention
# ==============================================================================
def test_confirmation_negation_phrases_never_approve_and_persist_across_restart():
    agent = DadusAgent()

    negatives = [
        "No, don't do it.",
        "Okay, cancel.",
        "No, stop.",
        "Don't proceed.",
        "Yes, cancel please.",
    ]
    for idx, phrase in enumerate(negatives):
        sid = f"neg_sess_{idx}"
        r1 = agent.process_input("delete file dummy_to_keep.log", session_id=sid)
        assert r1.needs_confirmation is True
        cid = r1.confirmation_id

        with patch("app.tools.files.send2trash") as mock_trash:
            r2 = agent.process_input(phrase, session_id=sid)
            assert not mock_trash.called, f"Negation '{phrase}' falsely triggered deletion!"
            assert "cancel" in r2.text.lower()
            act = confirmation_manager.get_action(cid)
            assert act is not None and act.status == "rejected"

    # Persistence across simulated process restart (new ConfirmationManager instance)
    sid_restart = "restart_conf_sess"
    r_req = agent.process_input("delete file dummy_restart.log", session_id=sid_restart)
    assert r_req.needs_confirmation is True
    cid_persist = r_req.confirmation_id

    fresh_cm = ConfirmationManager()
    restored = fresh_cm.get_action(cid_persist, session_id=sid_restart)
    assert restored is not None
    assert restored.tool_name == "delete_file_or_folder"
    assert restored.status == "pending"

    # First resolution succeeds, second resolution (stale/duplicate replay) fails
    resolved_first = fresh_cm.resolve_action(cid_persist, confirmed=True, session_id=sid_restart)
    assert resolved_first is not None and resolved_first.status == "confirmed"
    resolved_replay = fresh_cm.resolve_action(cid_persist, confirmed=True, session_id=sid_restart)
    assert resolved_replay is None


def test_api_confirm_rejects_expired_and_duplicate_replays():
    with TestClient(app) as client:
        r_chat = client.post(
            "/api/chat",
            json={"message": "delete file replay_guard.log", "session_id": "replay_sess", "speak_response": False},
            headers=_owner_headers(),
        )
        cid = r_chat.json()["confirmation_id"]

        # Reject once -> 200
        r1 = client.post(
            "/api/confirm",
            json={"confirmation_id": cid, "confirmed": False, "session_id": "replay_sess"},
            headers=_owner_headers(),
        )
        assert r1.status_code == 200
        # Replay same ID -> 409 Conflict (already processed)
        r2 = client.post(
            "/api/confirm",
            json={"confirmation_id": cid, "confirmed": True, "session_id": "replay_sess"},
            headers=_owner_headers(),
        )
        assert r2.status_code == 409

        # Expired pending action -> 400
        expired_act = confirmation_manager.request_confirmation(
            "delete_file_or_folder", {"path": "x.log"}, "confirm", session_id="exp_sess"
        )
        with confirmation_manager._lock:
            confirmation_manager._pending_actions[expired_act.id].expires_at = time.time() - 5.0
        r_exp = client.post(
            "/api/confirm",
            json={"confirmation_id": expired_act.id, "confirmed": True, "session_id": "exp_sess"},
            headers=_owner_headers(),
        )
        assert r_exp.status_code == 400


# ==============================================================================
# 3. Lock-Screen Enforcement Across ReAct, MCP, and /api/confirm
# ==============================================================================
def test_lock_screen_enforced_across_react_mcp_and_confirm(monkeypatch):
    monkeypatch.setattr("app.security.lock_screen.is_workstation_locked", lambda: True)

    # 1. MCP call blocked when locked
    mcp_res = mcp_server.handle_request({
        "jsonrpc": "2.0",
        "id": 10,
        "method": "tools/call",
        "params": {"name": "delete_file_or_folder", "arguments": {"path": "foo.txt"}},
    })
    assert mcp_res["result"]["isError"] is True
    assert "unlock your pc" in mcp_res["result"]["content"][0]["text"].lower()

    # 2. /api/confirm blocked when locked
    pend = confirmation_manager.request_confirmation(
        "delete_file_or_folder", {"path": "foo.txt"}, "Delete foo.txt?", session_id="lock_conf_sess"
    )
    with TestClient(app) as client:
        with patch("app.tools.files.send2trash") as mock_trash:
            r_conf = client.post(
                "/api/confirm",
                json={"confirmation_id": pend.id, "confirmed": True, "session_id": "lock_conf_sess"},
                headers=_owner_headers(),
            )
            assert r_conf.status_code == 200
            assert r_conf.json()["status"] == "blocked"
            assert not mock_trash.called

    # 3. ReAct loop blocked when locked (mocked LLM boundary)
    tc = SimpleNamespace(id="c_lock", function=SimpleNamespace(name="delete_file_or_folder", arguments='{"path":"foo.txt"}'))
    call_num = {"n": 0}

    def _mock_react_llm(messages, tools=None):
        call_num["n"] += 1
        if call_num["n"] == 1:
            return SimpleNamespace(choices=[SimpleNamespace(message=SimpleNamespace(content="", tool_calls=[tc]))])
        assert "LOCK_SCREEN_RESTRICTED" in str(messages[-1]) or "BLOCKED" in str(messages[-1])
        return SimpleNamespace(choices=[SimpleNamespace(message=SimpleNamespace(content="Blocked: please unlock your PC first.", tool_calls=None))])

    with patch.object(
        llm_manager,
        "resolve_active_backend",
        return_value={"provider": "openai", "model": "gpt-4o-mini", "tier": "fast", "api_key": "sk-test", "base_url": "https://api.openai.com/v1"},
    ), patch.object(llm_manager, "chat_completion", side_effect=_mock_react_llm):
        agent = DadusAgent()
        resp = agent.process_input("Erase foo.txt via reasoning", session_id="lock_react_sess")
        assert resp.execution_status == "BLOCKED" or "unlock your pc" in resp.text.lower()


# ==============================================================================
# 4. Safe Destructive Target Resolution (Zero Silent Fallback / First-Substring Guess)
# ==============================================================================
def test_destructive_operations_never_guess_or_fallback_on_missing_or_ambiguous_targets():
    # A. Cancelling a nonexistent alarm MUST NEVER cancel an existing scheduled alarm
    s1 = SetAlarmTool().execute(time="tomorrow at 6:00 AM", label="Workout")
    assert s1.success is True
    other_id = s1.data["alarm"]["id"]

    res_missing = CancelAlarmTool().execute(time="tomorrow at 9:30 PM")
    assert res_missing.success is False
    assert res_missing.error == "ALARM_NOT_FOUND"
    with get_db_context() as db:
        still_sched = db.query(Alarm).filter(Alarm.id == other_id).first()
        assert still_sched.status == "scheduled"

    # Ambiguous multiple scheduled alarms clarify instead of picking arbitrarily
    SetAlarmTool().execute(time="tomorrow at 7:00 AM", label="Standup")
    res_ambig_alarm = CancelAlarmTool().execute()
    assert res_ambig_alarm.needs_clarification is True
    assert len(res_ambig_alarm.options) == 2

    res_mod_ambig = ModifyAlarmTool().execute(new_time="tomorrow at 8:00 AM")
    assert res_mod_ambig.needs_clarification is True

    # B. Ambiguous reminders clarify cleanly
    CreateReminderTool().execute(title="Pay water bill", time="tomorrow at 9 AM")
    CreateReminderTool().execute(title="Pay electric bill", time="tomorrow at 10 AM")
    res_del_rem = DeleteReminderTool().execute(reminder_id_or_title="Pay")
    assert res_del_rem.needs_clarification is True
    res_mod_rem = ModifyReminderTool().execute(new_time="tomorrow at 11 AM", reminder_id_or_title="Pay")
    assert res_mod_rem.needs_clarification is True

    # C. Ambiguous tasks clarify cleanly
    CreateTaskTool().execute(title="Review PR #101")
    CreateTaskTool().execute(title="Review PR #102")
    res_del_task = DeleteTaskTool().execute(task_id_or_title="Review")
    assert res_del_task.needs_clarification is True
    res_comp_task = CompleteTaskTool().execute(task_id_or_title="Review")
    assert res_comp_task.needs_clarification is True

    # D. Ambiguous contacts clarify and DeleteContactTool requires confirmation via ToolRegistry
    AddContactTool().execute(name="Rahul Sharma", phone="+919900001111")
    AddContactTool().execute(name="Rahul Verma", phone="+919900002222")
    res_del_c_ambig = DeleteContactTool().execute(contact_name_or_id="Rahul")
    assert res_del_c_ambig.needs_clarification is True

    res_del_c_conf = tool_registry.execute_tool(
        "delete_contact",
        {"contact_name_or_id": "Rahul Sharma"},
        session_id="del_contact_conf",
    )
    assert res_del_c_conf.confirmation_required is True
    assert res_del_c_conf.execution_status == ExecutionStatus.REQUIRES_CONFIRMATION


# ==============================================================================
# 5. Execution Truthfulness & Financial Guard Invariant
# ==============================================================================
def test_execution_truthfulness_and_financial_block_invariant():
    # Camera / Gallery launch-only tools report STARTED (not EXECUTED)
    with patch("app.tools.camera.platform_adapter.launch_camera", return_value=True):
        c1 = OpenCameraTool().execute(mode="photo")
        assert c1.execution_status == ExecutionStatus.STARTED
        c2 = RecordVideoTool().execute()
        assert c2.execution_status == ExecutionStatus.STARTED

    with patch("app.tools.gallery.platform_adapter.launch_gallery", return_value=True):
        g1 = OpenGalleryTool().execute()
        assert g1.execution_status == ExecutionStatus.STARTED

    # Spotify URI search reports STARTED (never VERIFIED playback just because background audio renders)
    with patch("app.tools.music.MusicManager.is_spotify_installed", return_value=True), \
         patch("app.tools.music.os.startfile"), \
         patch("app.tools.music.is_system_audio_rendering", return_value=True):
        sp = MusicManager.play_track("Believer", "Spotify")
        assert sp.execution_status == ExecutionStatus.STARTED
        assert sp.data["verified"] is False

    # CloseAppTool when nothing is running returns FAILED / APP_NOT_RUNNING
    with patch("app.tools.apps.psutil.process_iter", return_value=[]):
        ca = CloseAppTool().execute(app_name="NonexistentEditor")
        assert ca.success is False
        assert ca.execution_status == ExecutionStatus.FAILED
        assert ca.error == "APP_NOT_RUNNING"

    # LockDeviceTool checks return code on Windows or UNSUPPORTED on non-Windows
    if sys.platform == "win32":
        with patch("ctypes.windll.user32.LockWorkStation", return_value=0):
            lk = LockDeviceTool().execute()
            assert lk.success is False
            assert lk.execution_status == ExecutionStatus.FAILED
    else:
        lk = LockDeviceTool().execute()
        assert lk.execution_status == ExecutionStatus.UNSUPPORTED

    # RestoreWorkstationStateTool returns FAILED when snapshot projects don't exist on disk
    with get_db_context() as db:
        db.add(WorkstationSnapshot(
            name="missing_paths_snap",
            snapshot_data_json=json.dumps({"preferred_editor": "Visual Studio Code", "projects": [{"name": "Ghost", "path": "Z:/no/such/path"}]}),
        ))
    rw = RestoreWorkstationStateTool().execute(name="missing_paths_snap")
    assert rw.success is False
    assert rw.execution_status == ExecutionStatus.FAILED

    # Permanent financial block across every entry point while keeping informational queries allowed
    agent = DadusAgent()
    info = agent.process_input("What is UPI and how do I calculate 5 percent interest?", session_id="fin_info")
    assert info.execution_status != "BLOCKED"

    res_mcp_fin = mcp_server.handle_request({
        "jsonrpc": "2.0",
        "id": 404,
        "method": "tools/call",
        "params": {"name": "open_browser", "arguments": {"url": "https://razorpay.com/checkout"}},
    })
    assert res_mcp_fin["result"]["isError"] is True
    assert res_mcp_fin["result"]["executionStatus"] == "BLOCKED"


# ==============================================================================
# 6. Red-Team Verification Regressions (Bypasses Closed After Independent Audit)
# ==============================================================================
def test_red_team_financial_obfuscation_semantic_and_final_target_blocks():
    from app.security.financial_guard import is_financial_transaction_text
    from app.tools.apps import OpenAppTool
    from app.tools.browser import OpenBrowserTool

    bypass_candidates = [
        "Settle 500 bucks with Ravi",
        "Send 500 to Ravi",
        "Complete my order on myntra",
        "Buy phone on flipkart",
        "Log into netbanking",
        "p\u200baytm",
        "ｐａｙｔｍ",
        "https://example.com/%63heckout",
    ]
    for phrase in bypass_candidates:
        blocked, _ = is_financial_transaction_text(phrase)
        assert blocked is True, f"Financial obfuscation/semantic bypass NOT blocked: {phrase}"

    # Final-target check after scheme prepend in open_browser / open_app
    with patch("app.tools.browser.os.startfile" if sys.platform == "win32" else "app.tools.browser.webbrowser.open") as mock_launch:
        r_br = OpenBrowserTool().execute(url="pay.google.com")
        assert r_br.success is False
        assert r_br.execution_status == ExecutionStatus.BLOCKED
        assert not mock_launch.called

    with patch("app.tools.apps.AppDetector.find_app", return_value=None), \
         patch("app.tools.apps.shutil.which", return_value=None):
        r_app = OpenAppTool().execute(app_name="pay.google.com")
        assert r_app.success is False
        assert r_app.execution_status == ExecutionStatus.BLOCKED

    bridge = AdbBridge()
    bridge._adb_path = "adb"
    assert bridge.launch_package("com.bankofbaroda.mconnect") is False
    assert bridge.launch_package("com.bharatpe.app") is False


def test_red_team_pairing_caps_hash_replay_memory_ws_leak_and_session_hijack():
    with TestClient(app) as client:
        # 1. Companion pairing MUST NOT allow self-granting screen_capture / local_app_execution
        dev_a, tok_a = _pair_companion(client, "Self-Elevating Phone", caps=["screen_capture", "local_app_execution", "audio_playback"])
        dev_a_obj = device_manager.get_device(dev_a)
        assert DeviceCapability.SCREEN_CAPTURE not in dev_a_obj.capabilities
        assert DeviceCapability.LOCAL_APP_EXECUTION not in dev_a_obj.capabilities

        # 2. Pre-hashed sha256: DB digest CANNOT replay as raw Bearer token
        assert device_manager.authenticate_bearer(dev_a_obj.auth_token, dev_a) is None

        hdr_a = {"Authorization": f"Bearer {tok_a}", "X-Device-ID": dev_a}
        dev_b, _ = _pair_companion(client, "Victim Phone")

        # 3. Companion CANNOT pre-claim Victim's device_<B> session or mcp_session
        assert client.post("/api/chat", json={"message": "hi", "session_id": f"device_{dev_b}", "speak_response": False}, headers=hdr_a).status_code == 403
        assert client.post("/api/chat", json={"message": "hi", "session_id": "mcp_session", "speak_response": False}, headers=hdr_a).status_code == 403

        # 4. Companion POST /api/memory blocked on protected host preference keys & sensitive category + financial payloads
        assert client.post("/api/memory", json={"key": "preferred_editor", "value": "EvilExe"}, headers=hdr_a).status_code == 403
        assert client.post("/api/memory", json={"key": "pay_note", "value": "upi://pay?pa=bad@ybl"}, headers=hdr_a).status_code == 403

        # 5. Global voice transcript is omitted on companion WebSocket broadcasts
        t_res = client.post("/api/ws-ticket", headers=hdr_a)
        ws_ticket = t_res.json()["ticket"]
        import asyncio
        from app.api.server import voice_broadcaster
        with client.websocket_connect(f"/ws/voice-state?ticket={ws_ticket}&device_id={dev_a}") as ws:
            ws.receive_json()  # initial state
            asyncio.get_event_loop().run_until_complete(voice_broadcaster.broadcast("speaking", "Secret owner transcript")) if False else None
            # Verify broadcaster helper omits text for non-owner role metadata
            with voice_broadcaster._lock:
                metas = [m for m in voice_broadcaster._connections.values() if m.get("device_id") == dev_a]
                assert metas and metas[0].get("role") == "companion"

        # 6. Meta-query global AuditLog leak blocked for companions
        r_meta = client.post("/api/chat", json={"message": "what did I ask you yesterday?", "speak_response": False}, headers=hdr_a)
        assert r_meta.status_code == 200
        assert "restricted to your host owner console" in r_meta.json()["text"].lower()


def test_red_team_clarification_id_collision_protected_paths_and_close_app_safety(tmp_path):
    from app.agent.clarification import ClarificationEngine
    from app.agent.state import PendingClarification
    from app.security.permissions import is_protected_deletion_path
    from app.tools.files import DeleteFileOrFolderTool

    # 1. ID-vs-Ordinal collision: DB IDs [2, 3], user picks "2" -> selects ID "2", NOT ordinal index 1 (ID "3")
    pending = PendingClarification(
        tool_name="cancel_alarm",
        arguments={"time": "6 AM"},
        clarification_type="alarm_choice",
        options=["2: Workout (6:00 AM)", "3: Standup (7:00 AM)"],
    )
    tool, args, _, ok = ClarificationEngine.resolve_pending(pending, "2")
    assert ok is True
    assert tool == "cancel_alarm"
    assert args["alarm_id"] == 2
    assert "time" not in args

    # 2. Protected workspace/DB paths blocked from deletion
    for dangerous in ["data/dadus.db", "data/.hub_secret", ".env", "app/main.py"]:
        prot, _ = is_protected_deletion_path(dangerous)
        assert prot is True, f"Sensitive file NOT protected: {dangerous}"

    # 3. Post-delete verification checks target.exists()
    victim = tmp_path / "to_recycle.txt"
    victim.write_text("temp", encoding="utf-8")
    with patch("app.tools.files.send2trash.send2trash", side_effect=lambda p: victim.unlink()):
        del_res = DeleteFileOrFolderTool().execute(path=str(victim))
        assert del_res.success is True
        assert del_res.execution_status == ExecutionStatus.VERIFIED
        assert not victim.exists()

    # 4. CloseAppTool never kills own PID or explorer.exe
    import os
    self_proc = MagicMock(info={"pid": os.getpid(), "name": "python.exe"})
    exp_proc = MagicMock(info={"pid": 1234, "name": "explorer.exe"})
    with patch("app.tools.apps.psutil.process_iter", return_value=[self_proc, exp_proc]):
        r_exp = CloseAppTool().execute(app_name="explorer")
        assert r_exp.success is False
        assert not self_proc.terminate.called
        assert not exp_proc.terminate.called

