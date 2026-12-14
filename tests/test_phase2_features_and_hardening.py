"""DADUS Phase 2 Comprehensive Engineering, Security, Agent, Desktop & Pipeline Regression Suite."""
import json
from datetime import datetime, timedelta
from types import SimpleNamespace
from unittest.mock import MagicMock, patch

import pytest
from fastapi.testclient import TestClient
from starlette.websockets import WebSocketDisconnect

from app.agent.agent import DadusAgent
from app.agent.llm_provider import llm_manager
from app.api.server import app
from app.config.settings import settings
from app.database.database import get_db_context
from app.database.models import Alarm, Reminder
from app.devices.device_manager import device_manager
from app.mcp.client import MCPClient
from app.mcp.server import mcp_server
from app.productivity.alarm_daemon import AlarmDaemon
from app.tools.apps import CloseAppTool, OpenAppTool
from app.tools.base import ExecutionStatus
from app.tools.gmail import GmailClient
from app.tools.reminders import CreateReminderTool, ModifyReminderTool, parse_natural_time
from app.voice.service import VoiceAgentService


def _pair_companion_device(client: TestClient, name: str = "Phase2 Companion"):
    owner_secret = device_manager.get_or_create_hub_secret()
    code_res = client.post(
        "/api/devices/pairing-code",
        json={"ttl_seconds": 300, "role": "companion"},
        headers={"Authorization": f"Bearer {owner_secret}"},
    )
    assert code_res.status_code == 200
    enr = client.post(
        "/api/devices/auto-enroll",
        json={
            "device_name": name,
            "device_type": "android_mobile",
            "pairing_code": code_res.json()["pairing_code"],
        },
    )
    assert enr.status_code == 200
    d = enr.json()
    return d["device_id"], d["auth_token"]


# ==============================================================================
# 1. Phase 2 WebSocket Ticket Security (Zero Reusable Tokens in WS URLs)
# ==============================================================================
def test_websocket_rejects_reusable_query_token_and_enforces_single_use_ticket():
    with TestClient(app) as client:
        assert client.post("/api/ws-ticket").status_code == 401

        dev_id, token = _pair_companion_device(client, "WS Ticket Phone")
        hdrs = {"Authorization": f"Bearer {token}", "X-Device-ID": dev_id}

        # Passing raw reusable Bearer token in URL query string MUST be rejected
        with pytest.raises(WebSocketDisconnect) as exc_raw:
            with client.websocket_connect(f"/ws/voice-state?token={token}&device_id={dev_id}"):
                pass
        assert exc_raw.value.code == 1008

        # Mint single-use ticket
        t_res = client.post("/api/ws-ticket", headers=hdrs)
        assert t_res.status_code == 200
        ticket = t_res.json()["ticket"]

        # Wrong device binding rejected without burning or reusing ticket across devices
        with pytest.raises(WebSocketDisconnect) as exc_wrong_dev:
            with client.websocket_connect(f"/ws/voice-state?ticket={ticket}&device_id=dev_impostor"):
                pass
        assert exc_wrong_dev.value.code == 1008

        # Mint fresh ticket and connect cleanly
        ticket2 = client.post("/api/ws-ticket", headers=hdrs).json()["ticket"]
        with client.websocket_connect(f"/ws/voice-state?ticket={ticket2}&device_id={dev_id}") as ws:
            msg = ws.receive_json()
            assert msg["type"] == "state"

        # Replay of consumed ticket rejected
        with pytest.raises(WebSocketDisconnect) as exc_replay:
            with client.websocket_connect(f"/ws/voice-state?ticket={ticket2}&device_id={dev_id}"):
                pass
        assert exc_replay.value.code == 1008


# ==============================================================================
# 2. Agent Intelligence: Preferences, Reminders Clarify/Modify, Corrections
# ==============================================================================
def test_preference_vs_code_classified_as_editor_not_music():
    agent = DadusAgent()
    resp = agent.process_input("Remember that I prefer VS Code.", session_id="p2_pref_editor")
    assert resp.status == "DONE"
    assert resp.tool_called == "store_memory"
    assert resp.tool_result["data"]["key"] == "preferred_editor"
    assert resp.tool_result["data"]["value"] == "Visual Studio Code"


def test_create_reminder_clarifies_missing_title_then_modifies_time():
    agent = DadusAgent()
    sid = "p2_rem_flow"

    # Missing title triggers clarification rather than fabricating a fake title
    r1 = agent.process_input("Create a reminder for tomorrow at 9 AM.", session_id=sid)
    assert r1.needs_clarification is True
    assert r1.status == "WAITING_CLARIFICATION"

    # Providing title finishes creating the reminder
    r2 = agent.process_input("Submit expense report", session_id=sid)
    assert r2.status == "DONE"
    assert r2.tool_called == "create_reminder"
    assert r2.tool_result["execution_status"] == "VERIFIED"
    assert "Submit expense report" in r2.text

    # Follow-up modification: "Change that reminder to 10 AM."
    r3 = agent.process_input("Change that reminder to 10 AM.", session_id=sid)
    assert r3.status == "DONE"
    assert r3.tool_called == "modify_reminder"
    assert "10:00 AM" in r3.text

    with get_db_context() as db:
        rems = db.query(Reminder).filter(Reminder.title == "Submit expense report").all()
        assert len(rems) == 1
        assert rems[0].target_time.hour == 10
        assert rems[0].target_time.minute == 0


def test_invalid_reminder_and_schedule_times_rejected_truthfully():
    with pytest.raises(ValueError):
        parse_natural_time("25:99")
    with pytest.raises(ValueError):
        parse_natural_time("not a valid time at all")

    tool = CreateReminderTool()
    res = tool.execute(title="Test", time="25:99")
    assert res.success is False
    assert res.execution_status == ExecutionStatus.FAILED


def test_calendar_event_missing_fields_clarifies_without_inventing():
    agent = DadusAgent()
    r1 = agent.process_input("Create a calendar event.", session_id="p2_cal_clarify")
    assert r1.needs_clarification is True
    assert r1.status == "WAITING_CLARIFICATION"

    r2 = agent.process_input("Design Review", session_id="p2_cal_clarify")
    assert r2.needs_clarification is True  # Still needs time!

    r3 = agent.process_input("tomorrow at 3 PM", session_id="p2_cal_clarify")
    assert r3.status == "DONE"
    assert r3.tool_called == "create_schedule_item"
    assert "Design Review" in r3.text


def test_agent_handles_actually_redirection_and_search_result_selection():
    agent = DadusAgent()
    sid = "p2_corr_flow"

    # Trigger music clarification then redirect with "Actually, close Notepad."
    r1 = agent.process_input("Play Believer.", session_id=sid)
    assert r1.needs_clarification is True

    with patch("app.tools.apps.psutil.process_iter", return_value=[]):
        r2 = agent.process_input("Actually, close Notepad.", session_id=sid)
        assert r2.tool_called == "close_app"
        assert r2.needs_clarification is False

    # "Open the second result" without structured results must respond honestly, never play 'relaxing music'
    r3 = agent.process_input("Search for Python tutorials.", session_id=sid)
    assert r3.tool_called == "search_web"
    r4 = agent.process_input("Open the second result.", session_id=sid)
    assert r4.tool_called is None
    assert "external browser" in r4.text.lower()


def test_llm_malformed_json_arguments_do_not_crash_router_or_react(monkeypatch):
    monkeypatch.setattr(settings, "OPENAI_API_KEY", "sk-test-valid-key-123456")

    def bad_json_llm(messages, tools=None, backend_override=None):
        tc = SimpleNamespace(
            id="bad_call_1",
            function=SimpleNamespace(name="get_current_time", arguments="{not valid json")
        )
        return SimpleNamespace(choices=[SimpleNamespace(message=SimpleNamespace(content=None, tool_calls=[tc]))])

    monkeypatch.setattr(llm_manager, "chat_completion", bad_json_llm)
    agent = DadusAgent()
    resp = agent.process_input("What time is it right now via LLM?", session_id="p2_malformed_json")
    assert resp.status == "DONE"
    assert resp.tool_called == "get_current_time"


# ==============================================================================
# 3. Windows App Launch / Close Verification & Daemons & Gmail & MCP
# ==============================================================================
def test_open_app_browser_fallback_failure_reported_honestly():
    tool = OpenAppTool()
    with patch("app.tools.apps.AppDetector.find_app", return_value=None), \
         patch("app.tools.apps.shutil.which", return_value=None), \
         patch("app.tools.browser.launch_browser_url_verified", return_value=(False, ExecutionStatus.FAILED, "Browser error")):
        res = tool.execute(app_name="chatgpt")
        assert res.success is False
        assert res.execution_status == ExecutionStatus.FAILED


def test_close_app_waits_for_process_exit_and_verifies():
    mock_proc = MagicMock()
    mock_proc.info = {"pid": 99991, "name": "notepad.exe"}
    tool = CloseAppTool()
    with patch("app.tools.apps.psutil.process_iter", return_value=[mock_proc]), \
         patch("app.tools.apps.psutil.wait_procs", return_value=([mock_proc], [])):
        res = tool.execute(app_name="Notepad")
        assert res.success is True
        assert res.execution_status == ExecutionStatus.VERIFIED
        assert res.data["closed_processes"] == 1


@patch("app.productivity.alarm_daemon.notifications.show_desktop_notification", return_value=True)
@patch("app.productivity.alarm_daemon.get_tts_provider")
def test_alarm_daemon_weekends_recurrence(mock_tts, mock_notif):
    # Saturday 10:00 AM in past -> should schedule next weekend day (Sunday or next Saturday)
    sat = datetime(2026, 11, 21, 8, 0, 0)  # Saturday
    with get_db_context() as db:
        a = Alarm(label="Weekend Run", target_time=sat, status="scheduled", recurrence="weekends")
        db.add(a)
        db.flush()
        aid = a.id

    daemon = AlarmDaemon()
    with patch.object(daemon, "_play_alarm_sound"):
        daemon._check_due_alarms()

    with get_db_context() as db:
        old = db.query(Alarm).filter(Alarm.id == aid).first()
        assert old.status == "triggered"
        nxt = db.query(Alarm).filter(Alarm.label == "Weekend Run", Alarm.status == "scheduled").first()
        assert nxt is not None
        assert nxt.target_time.weekday() in (5, 6)


def test_gmail_get_token_does_not_return_expired_token(tmp_path, monkeypatch):
    tok_file = tmp_path / "gmail_token.json"
    past = (datetime.utcnow() - timedelta(hours=1)).isoformat() + "Z"
    tok_file.write_text(json.dumps({"access_token": "expired_tok", "expiry": past}), encoding="utf-8")

    monkeypatch.delenv("GMAIL_ACCESS_TOKEN", raising=False)
    monkeypatch.setattr(GmailClient, "TOKEN_PATHS", [tok_file])
    assert GmailClient.get_token() is None


def test_voice_service_rejects_overlapping_manual_triggers():
    service = VoiceAgentService()
    assert service._turn_lock.acquire(blocking=False) is True
    try:
        with patch("app.voice.service.threading.Thread") as mock_thread:
            service.trigger_wake_manually("open notepad")
            assert not mock_thread.called
    finally:
        service._turn_lock.release()


def test_mcp_server_enforces_confirmation_and_validates_args():
    client = MCPClient(mcp_server)
    bad = client.send_request("tools/call", {"name": "get_current_time", "arguments": "not-a-dict"})
    assert bad["error"]["code"] == -32602

    conf = client.call_tool("delete_file_or_folder", {"path": r"C:\temp\mcp_test_delete.log"})
    res = conf["result"]
    assert res["confirmationRequired"] is True
    assert res["executionStatus"] == "REQUIRES_CONFIRMATION"
    assert res["isError"] is True
