"""Phase 1.1 Complete Execution Verification & Regression Hardening Tests."""
from unittest.mock import patch, MagicMock
import pytest
from fastapi.testclient import TestClient

from app.api.server import app
from app.agent.agent import DadusAgent
from app.agent.router import intent_router
from app.agent.llm_provider import llm_manager
from app.config.settings import settings
from app.tools.base import BaseTool, ToolResult, ExecutionStatus
from app.tools.registry import tool_registry
from app.tools.apps import OpenAppTool
from app.tools.projects import OpenFolderTool, FindProjectAndOpenTool
from app.tools.system import SetVolumeTool, MuteVolumeTool
from app.tools.media import AdjustVolumeTool
from pydantic import BaseModel


# =====================================================================
# A. OpenAppTool Process/Window Verification & Failure
# =====================================================================
def test_open_app_missing_application():
    res = OpenAppTool().execute(app_name="NonExistentApp_Phase1_1_XYZ")
    assert res.success is False
    assert res.execution_status == ExecutionStatus.FAILED
    assert res.error == "APP_NOT_FOUND"


def test_open_app_process_launch_failure():
    with patch("app.tools.apps.focus_existing_app", return_value=False), \
         patch("os.path.exists", return_value=False), \
         patch("subprocess.Popen", side_effect=OSError("Access denied")):
        res = OpenAppTool().execute(app_name="Notepad")
        assert res.success is False
        assert res.execution_status == ExecutionStatus.FAILED


# =====================================================================
# B. OpenFolderTool & FindProjectAndOpenTool
# =====================================================================
def test_open_folder_missing_folder():
    res = OpenFolderTool().execute(folder_path="C:\\NonExistent_Folder_99999")
    assert res.success is False
    assert res.execution_status == ExecutionStatus.FAILED
    assert res.error == "FOLDER_NOT_FOUND"


def test_find_project_missing_and_editor_failure(tmp_path):
    res_missing = FindProjectAndOpenTool().execute(project_name="TotallyMissingRepo_99999")
    assert res_missing.success is False
    assert res_missing.execution_status == ExecutionStatus.FAILED

    proj_dir = tmp_path / "my_demo_proj"
    proj_dir.mkdir()
    mock_proc = MagicMock()
    mock_proc.poll.return_value = 1  # Non-zero exit failure

    with patch("app.tools.projects.locate_project_folder", return_value=proj_dir), \
         patch("subprocess.Popen", return_value=mock_proc), \
         patch("os.startfile", side_effect=OSError("Explorer failed")):
        res_fail = FindProjectAndOpenTool().execute(project_name="my_demo_proj")
        assert res_fail.success is False
        assert res_fail.execution_status == ExecutionStatus.FAILED


# =====================================================================
# C. Volume & Mute Read-Back Verification
# =====================================================================
def test_set_volume_readback_verified_and_mismatch():
    mock_vol = MagicMock()
    with patch("pycaw.pycaw.AudioUtilities.GetSpeakers") as mock_speakers:
        mock_speakers.return_value.EndpointVolume = mock_vol

        # 1. Exact match -> VERIFIED
        mock_vol.GetMasterVolumeLevelScalar.return_value = 0.40
        res_ok = SetVolumeTool().execute(level=40)
        assert res_ok.success is True
        assert res_ok.execution_status == ExecutionStatus.VERIFIED
        assert res_ok.data["verified"] is True

        # 2. Mismatch -> FAILED
        mock_vol.GetMasterVolumeLevelScalar.return_value = 0.85
        res_bad = SetVolumeTool().execute(level=20)
        assert res_bad.success is False
        assert res_bad.execution_status == ExecutionStatus.FAILED
        assert res_bad.error == "VOLUME_MISMATCH"

        # 3. Unreadable -> UNKNOWN
        mock_vol.GetMasterVolumeLevelScalar.return_value = None
        res_unk = SetVolumeTool().execute(level=50)
        assert res_unk.execution_status == ExecutionStatus.UNKNOWN
        assert res_unk.data["verified"] is False


def test_mute_volume_readback_verified_and_mismatch():
    mock_vol = MagicMock()
    with patch("pycaw.pycaw.AudioUtilities.GetSpeakers") as mock_speakers:
        mock_speakers.return_value.EndpointVolume = mock_vol

        mock_vol.GetMute.return_value = 1
        res_ok = MuteVolumeTool().execute(mute=True)
        assert res_ok.success is True
        assert res_ok.execution_status == ExecutionStatus.VERIFIED

        mock_vol.GetMute.return_value = 0
        res_bad = MuteVolumeTool().execute(mute=True)
        assert res_bad.success is False
        assert res_bad.execution_status == ExecutionStatus.FAILED
        assert res_bad.error == "MUTE_MISMATCH"


def test_adjust_volume_readback_mismatch():
    mock_vol = MagicMock()
    with patch("pycaw.pycaw.AudioUtilities.GetSpeakers") as mock_speakers:
        mock_speakers.return_value.EndpointVolume = mock_vol
        # Initial 50%, request +10% -> 60%, but read-back returns 50%
        mock_vol.GetMasterVolumeLevelScalar.side_effect = [0.50, 0.50]
        res = AdjustVolumeTool().execute(delta=10, direction="higher")
        assert res.success is False
        assert res.execution_status == ExecutionStatus.FAILED
        assert res.error == "VOLUME_MISMATCH"


# =====================================================================
# D. Tool Status Propagation Through Agent, ReAct & API
# =====================================================================
class _DummyInput(BaseModel):
    mode: str = "fail"


class _DummyStatusTool(BaseTool):
    name = "_test_dummy_status_tool"
    description = "Test tool for ExecutionStatus propagation."
    args_schema = _DummyInput

    def execute(self, mode: str = "fail") -> ToolResult:
        if mode == "fail":
            return ToolResult(tool_name=self.name, success=False, execution_status=ExecutionStatus.FAILED, message="", error="BOOM")
        if mode == "unknown":
            return ToolResult(tool_name=self.name, success=True, execution_status=ExecutionStatus.UNKNOWN, message="")
        return ToolResult(tool_name=self.name, success=True, execution_status=ExecutionStatus.STARTED, message="Action started.")


def test_agent_never_turns_failed_or_unknown_into_done_boss():
    tool_registry.register(_DummyStatusTool())
    agent = DadusAgent()
    session = agent.get_or_create_session("prop_test_sess")

    resp_fail = agent._execute_and_observe_tool(session, "_test_dummy_status_tool", {"mode": "fail"}, "test fail")
    assert resp_fail.status == "ERROR"
    assert resp_fail.execution_status == "FAILED"
    assert "Done, boss" not in resp_fail.text
    assert "failed" in resp_fail.text.lower()

    resp_unk = agent._execute_and_observe_tool(session, "_test_dummy_status_tool", {"mode": "unknown"}, "test unknown")
    assert resp_unk.status == "UNKNOWN"
    assert resp_unk.execution_status == "UNKNOWN"
    assert "could not be verified" in resp_unk.text.lower()

    resp_start = agent._execute_and_observe_tool(session, "_test_dummy_status_tool", {"mode": "started"}, "test start")
    assert resp_start.execution_status == "STARTED"
    assert resp_start.text == "Action started."


def test_api_chat_exposes_execution_status():
    from app.devices.device_manager import device_manager
    owner_secret = device_manager.get_or_create_hub_secret()
    client = TestClient(app, headers={"Authorization": f"Bearer {owner_secret}"})
    resp = client.post("/api/chat", json={"message": "What time is it?", "session_id": "api_status_prop", "speak_response": False})
    assert resp.status_code == 200
    data = resp.json()
    assert data["execution_status"] in ("EXECUTED", "VERIFIED")


def test_react_loop_passes_failure_truthfulness_to_llm(monkeypatch):
    from types import SimpleNamespace
    monkeypatch.setattr(settings, "OPENAI_API_KEY", "sk-test-valid-key-123456")
    seen_observations = []

    def fake_chat(messages, tools=None, backend_override=None):
        tool_msgs = [m for m in messages if m.get("role") == "tool"]
        if not tool_msgs:
            tc = SimpleNamespace(id="c1", function=SimpleNamespace(name="open_app", arguments='{"app_name": "MissingApp999"}'))
            return SimpleNamespace(choices=[SimpleNamespace(message=SimpleNamespace(content=None, tool_calls=[tc]))])
        seen_observations.append(tool_msgs[0]["content"])
        return SimpleNamespace(choices=[SimpleNamespace(message=SimpleNamespace(content="Boss, opening MissingApp999 failed because it was not found.", tool_calls=None))])

    monkeypatch.setattr(llm_manager, "chat_completion", fake_chat)
    agent = DadusAgent()
    resp = agent.process_input("Please try opening MissingApp999", session_id="react_fail_prop")
    assert resp.status == "ERROR"
    assert resp.execution_status == "FAILED"
    assert len(seen_observations) == 1
    assert '"execution_status": "FAILED"' in seen_observations[0]
    assert "truthfulness_rule" in seen_observations[0]


# =====================================================================
# E. Offline Routing & Email Confirmation Policy
# =====================================================================
def test_offline_routing_for_list_apps_and_modify_alarm():
    t_apps, _ = intent_router.route_intent("Show installed apps", [])
    assert t_apps is not None and t_apps.tool_name == "list_installed_apps"

    t_alarm, _ = intent_router.route_intent("Change my alarm to 8 AM", [])
    assert t_alarm is not None and t_alarm.tool_name == "modify_alarm"
    assert t_alarm.arguments["new_time"] == "8 AM"


def test_send_email_retains_confirmation_policy():
    res = tool_registry.execute_tool(
        name="send_email",
        arguments={"to": "test@example.com", "subject": "Hi", "body": "Hello"},
        bypass_confirmation=False
    )
    assert res.confirmation_required is True
    assert res.execution_status == ExecutionStatus.REQUIRES_CONFIRMATION


# =====================================================================
# F. Security Hardening & Planner Step Status
# =====================================================================
def test_device_tokens_are_hashed_at_rest_and_verified():
    from app.devices.device_manager import device_manager, DeviceType
    from app.database.database import get_db_context
    from app.database.models import PairedDevice

    dev, raw_token = device_manager.pair_new_device("Security Audit Phone", DeviceType.ANDROID_MOBILE)
    assert dev.auth_token.startswith("sha256:")
    assert raw_token not in dev.auth_token
    assert device_manager.authenticate_device(dev.device_id, raw_token) is True
    assert device_manager.authenticate_device(dev.device_id, "wrong_token") is False

    with get_db_context() as db:
        row = db.query(PairedDevice).filter(PairedDevice.device_id == dev.device_id).first()
        assert row is not None
        assert row.auth_token.startswith("sha256:")
        assert raw_token not in row.auth_token


def test_api_security_middleware_blocks_untrusted_origin_and_bad_bearer():
    from app.devices.device_manager import device_manager, DeviceType
    client = TestClient(app)

    # Untrusted Origin rejected
    r_csrf = client.post("/api/settings/llm", json={"provider": "auto"}, headers={"Origin": "https://evil.example.com"})
    assert r_csrf.status_code == 403

    # Invalid Bearer token rejected
    r_bad = client.get("/api/devices", headers={"Authorization": "Bearer invalid-token-xyz"})
    assert r_bad.status_code == 401

    # Valid Bearer token accepted
    dev, raw_token = device_manager.pair_new_device("Auth Test Client", DeviceType.WEB_CLIENT)
    r_ok = client.get("/api/devices", headers={"Authorization": f"Bearer {raw_token}", "X-Device-ID": dev.device_id})
    assert r_ok.status_code == 200


def test_planner_marks_remaining_steps_skipped_on_failure():
    from app.agent.planner import task_planner, ExecutionPlan, PlanStep
    plan = ExecutionPlan(
        goal="Test failure skip",
        explanation="Test",
        steps=[
            PlanStep(step_number=1, tool_name="open_folder", arguments={"folder_path": "C:\\DoesNotExist_999"}, description="Missing"),
            PlanStep(step_number=2, tool_name="get_current_time", arguments={}, description="Time"),
        ]
    )
    ok, msg, results = task_planner.execute_plan(plan, "test")
    assert ok is False
    assert len(results) == 2
    assert results[0]["status"] == "failed"
    assert results[1]["status"] == "skipped"
