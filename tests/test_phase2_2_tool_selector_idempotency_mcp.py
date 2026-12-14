"""Phase 2.2 tests: dynamic ToolSelector pruning, execution idempotency, retries, intentional repeats, and MCP filtering."""
import json
from types import SimpleNamespace
from unittest.mock import patch
from fastapi.testclient import TestClient

from app.agent.agent import DadusAgent
from app.agent.llm_provider import llm_manager
from app.agent.metrics import routing_metrics
from app.agent.router import PlannedToolCall
from app.api.server import app
from app.config.settings import settings
from app.database.database import get_db_context
from app.database.models import TaskItem
from app.devices.device_manager import ConnectedDevice, DeviceCapability, DeviceType, device_manager
from app.mcp.server import mcp_server
from app.security.permissions import Capability, permission_manager
from app.tools.base import BaseTool, ExecutionStatus, PermissionLevel, ToolResult
from app.tools.registry import tool_registry
from app.tools.selector import TOOL_DOMAINS
from pydantic import BaseModel


def _owner_headers():
    return {"Authorization": f"Bearer {device_manager.get_or_create_hub_secret()}"}


def test_tool_selector_covers_catalog_and_prunes_schema_payloads():
    registered = {t.name for t in tool_registry.list_tools() if not t.name.startswith("_test_")}
    assert registered.issubset(set(TOOL_DOMAINS.keys()))

    full_json_len = len(json.dumps(tool_registry.get_openai_tools()))

    # 1. Email + contact query selects gmail + contacts without sending all 61 schemas
    email_schemas = tool_registry.select_openai_tools(
        query="draft an email to Rahul about the backend interview",
        complexity="complex",
    )
    email_names = {s["function"]["name"] for s in email_schemas}
    assert {"draft_email", "send_email", "find_contact", "read_latest_email"}.issubset(email_names)
    assert len(email_schemas) < 30
    assert len(json.dumps(email_schemas)) < full_json_len * 0.55

    # 2. File/project query selects file & project tools without email/camera bloat
    file_schemas = tool_registry.select_openai_tools(
        query="find my resume pdf in downloads and clean old logs",
        complexity="standard",
    )
    file_names = {s["function"]["name"] for s in file_schemas}
    assert {"search_files", "open_folder", "clean_logs"}.issubset(file_names)
    assert len(file_schemas) <= 18
    assert "record_video" not in file_names

    # 3. Dynamically registered custom tools are preserved (never hidden by selector)
    class _CustomArgs(BaseModel):
        val: str = "x"

    class _CustomTool(BaseTool):
        name = "_test_phase22_custom_tool"
        description = "Temporary custom plugin tool"
        permission_level = PermissionLevel.SAFE
        args_schema = _CustomArgs

        def execute(self, val: str = "x") -> ToolResult:
            return ToolResult(tool_name=self.name, success=True, message=val)

    tool_registry.register(_CustomTool())
    try:
        custom_sel = {t.name for t in tool_registry.select_tools(query="check my email")}
        assert "_test_phase22_custom_tool" in custom_sel
    finally:
        tool_registry._tools.pop("_test_phase22_custom_tool", None)


def test_selector_enforces_companion_capability_and_lock_screen_boundaries():
    comp = ConnectedDevice(
        device_id="comp_sel_01",
        name="Guest Phone",
        device_type=DeviceType.ANDROID_MOBILE,
        role="companion",
        capabilities=[DeviceCapability.AUDIO_PLAYBACK],
        auth_token="tok_sel_1",
    )
    device_manager.register_device(comp, persist=False)

    comp_tools = {t.name for t in tool_registry.select_tools(query="delete file and check tasks", device_id="comp_sel_01")}
    assert "list_tasks" in comp_tools
    assert "delete_file_or_folder" not in comp_tools
    assert "open_app" not in comp_tools

    # Disabled capability hides those tools from selector
    try:
        permission_manager.set_permission(Capability.GMAIL_ACCOUNT, False)
        no_gmail = {t.name for t in tool_registry.select_tools(query="read latest email")}
        assert "read_latest_email" not in no_gmail
        assert "send_email" not in no_gmail
    finally:
        permission_manager.set_permission(Capability.GMAIL_ACCOUNT, True)

    # Locked workstation only selects SAFE_LOCK_SCREEN_TOOLS
    with patch("app.security.lock_screen.is_workstation_locked", return_value=True):
        locked_sel = {t.name for t in tool_registry.select_tools(query="send email or open folder")}
        assert "send_email" not in locked_sel
        assert "open_folder" not in locked_sel


def test_llm_router_and_react_receive_pruned_tools_while_simple_stays_deterministic(monkeypatch):
    routing_metrics.reset()
    seen_tool_counts = []

    def fake_chat(messages, tools=None, backend_override=None):
        seen_tool_counts.append(len(tools or []))
        if len(seen_tool_counts) == 1:
            tc = SimpleNamespace(
                id="c1",
                function=SimpleNamespace(name="search_emails", arguments='{"query": "interview"}'),
            )
            return SimpleNamespace(choices=[SimpleNamespace(message=SimpleNamespace(content="", tool_calls=[tc]))])
        return SimpleNamespace(
            choices=[SimpleNamespace(message=SimpleNamespace(content="Checked your emails, boss.", tool_calls=None))]
        )

    monkeypatch.setattr(settings, "OPENAI_API_KEY", "sk-test-phase22-key-0001")
    agent = DadusAgent()

    # Deterministic commands must STILL run with 0 LLM calls
    with patch.object(llm_manager, "chat_completion", side_effect=AssertionError("Simple command must not call LLM")):
        assert agent.process_input("What time is it?", session_id="p22_det").status == "DONE"
        assert agent.process_input("Turn up the volume", session_id="p22_det").status in ("DONE", "ERROR")

    # Complex query uses LLM with pruned schemas (< 61 tools)
    mock_email_res = ToolResult(
        tool_name="search_emails",
        success=True,
        execution_status=ExecutionStatus.VERIFIED,
        message="Found 1 interview invitation from Acme Corp.",
        data={"emails": [{"subject": "Backend Interview", "sender": "hr@acme.com"}]},
    )
    with patch.object(llm_manager, "chat_completion", side_effect=fake_chat), \
         patch("app.tools.gmail.SearchEmailsTool.execute", return_value=mock_email_res):
        resp = agent.process_input("Search my emails for interview invitations and summarize them", session_id="p22_llm")
        assert resp.status == "DONE"
        assert len(seen_tool_counts) == 2
        assert all(0 < c < 30 for c in seen_tool_counts), f"Expected pruned tool lists, got {seen_tool_counts}"


def test_tool_idempotency_replay_conflict_retry_and_intentional_repeats():
    # 1. Duplicate retry with same idempotency_key executes ONLY once
    r1 = tool_registry.execute_tool(
        "create_task",
        {"title": "Idem unique task alpha", "priority": "high"},
        session_id="p22_idem",
        idempotency_key="idem-task-1",
    )
    r2 = tool_registry.execute_tool(
        "create_task",
        {"title": "Idem unique task alpha", "priority": "high"},
        session_id="p22_idem",
        idempotency_key="idem-task-1",
    )
    assert r1.success is True
    assert r2.success is True
    assert r2.data.get("idempotent_replay") is True
    assert r1.data["id"] == r2.data["id"]

    with get_db_context() as db:
        count = db.query(TaskItem).filter(TaskItem.title == "Idem unique task alpha").count()
        assert count == 1

    # 2. Same key with DIFFERENT arguments rejects safely with IDEMPOTENCY_CONFLICT
    r_conflict = tool_registry.execute_tool(
        "create_task",
        {"title": "Different payload"},
        session_id="p22_idem",
        idempotency_key="idem-task-1",
    )
    assert r_conflict.success is False
    assert r_conflict.error == "IDEMPOTENCY_CONFLICT"

    # 3. Two INTENTIONAL requests (different or absent keys) both execute normally!
    i1 = tool_registry.execute_tool("create_task", {"title": "Intentional Repeat Task"}, session_id="p22_idem")
    i2 = tool_registry.execute_tool("create_task", {"title": "Intentional Repeat Task"}, session_id="p22_idem")
    assert i1.success is True and i2.success is True
    assert i1.data["id"] != i2.data["id"]

    # 4. Transient FAILED execution remains retryable with the SAME idempotency_key
    calls = {"n": 0}

    class _FlakyArgs(BaseModel):
        item: str = "x"

    class _FlakyTool(BaseTool):
        name = "_test_flaky_retry_tool"
        description = "Fails once then succeeds"
        permission_level = PermissionLevel.SAFE
        args_schema = _FlakyArgs

        def execute(self, item: str = "x") -> ToolResult:
            calls["n"] += 1
            if calls["n"] == 1:
                return ToolResult(tool_name=self.name, success=False, execution_status=ExecutionStatus.FAILED, message="transient glitch", error="TRANSIENT")
            return ToolResult(tool_name=self.name, success=True, execution_status=ExecutionStatus.EXECUTED, message="recovered", data={"attempt": calls["n"]})

    tool_registry.register(_FlakyTool())
    try:
        f1 = tool_registry.execute_tool("_test_flaky_retry_tool", {"item": "a"}, session_id="p22_idem", idempotency_key="retry-flaky-1")
        assert f1.success is False
        f2 = tool_registry.execute_tool("_test_flaky_retry_tool", {"item": "a"}, session_id="p22_idem", idempotency_key="retry-flaky-1")
        assert f2.success is True and f2.data["attempt"] == 2
        f3 = tool_registry.execute_tool("_test_flaky_retry_tool", {"item": "a"}, session_id="p22_idem", idempotency_key="retry-flaky-1")
        assert f3.success is True and f3.data["attempt"] == 2 and f3.data.get("idempotent_replay") is True
        assert calls["n"] == 2
    finally:
        tool_registry._tools.pop("_test_flaky_retry_tool", None)


def test_api_chat_idempotency_preserves_confirmations_and_intentional_repeats():
    with TestClient(app) as client:
        # 1. Duplicate /api/chat with same Idempotency-Key returns same confirmation without duplicate turns
        c1 = client.post(
            "/api/chat",
            json={"message": "Create task Ship release notes", "session_id": "p22_api_sess", "speak_response": False, "idempotency_key": "chat-req-1"},
            headers=_owner_headers(),
        )
        c2 = client.post(
            "/api/chat",
            json={"message": "Create task Ship release notes", "session_id": "p22_api_sess", "speak_response": False},
            headers={**_owner_headers(), "Idempotency-Key": "chat-req-1"},
        )
        assert c1.status_code == 200 and c2.status_code == 200
        assert c1.json()["tool_result"]["data"]["id"] == c2.json()["tool_result"]["data"]["id"]

        # 2. Intentional repeat request without reusing the key creates a second task
        c3 = client.post(
            "/api/chat",
            json={"message": "Create task Ship release notes", "session_id": "p22_api_sess", "speak_response": False, "idempotency_key": "chat-req-2"},
            headers=_owner_headers(),
        )
        assert c3.status_code == 200
        assert c3.json()["tool_result"]["data"]["id"] != c1.json()["tool_result"]["data"]["id"]

        # 3. Confirmation-required operation preserves confirmation gate and prevents double execution on confirm replay
        d1 = client.post(
            "/api/chat",
            json={"message": f"Delete task {c1.json()['tool_result']['data']['id']}", "session_id": "p22_api_sess", "speak_response": False, "idempotency_key": "del-req-1"},
            headers=_owner_headers(),
        )
        d2 = client.post(
            "/api/chat",
            json={"message": f"Delete task {c1.json()['tool_result']['data']['id']}", "session_id": "p22_api_sess", "speak_response": False, "idempotency_key": "del-req-1"},
            headers=_owner_headers(),
        )
        assert d1.json()["needs_confirmation"] is True
        assert d1.json()["confirmation_id"] == d2.json()["confirmation_id"]
        cid = d1.json()["confirmation_id"]

        conf1 = client.post("/api/confirm", json={"confirmation_id": cid, "confirmed": True, "session_id": "p22_api_sess"}, headers=_owner_headers())
        conf2 = client.post("/api/confirm", json={"confirmation_id": cid, "confirmed": True, "session_id": "p22_api_sess"}, headers=_owner_headers())
        assert conf1.status_code == 200
        assert conf2.status_code == 409


def test_mcp_filtering_security_and_idempotency():
    comp = ConnectedDevice(
        device_id="mcp_comp_01",
        name="MCP Guest",
        device_type=DeviceType.ANDROID_MOBILE,
        role="companion",
        capabilities=[DeviceCapability.AUDIO_PLAYBACK],
        auth_token="tok_mcp_comp",
    )
    device_manager.register_device(comp, persist=False)

    # 1. Domain/query filtered tools/list
    gmail_tools = mcp_server.handle_request(
        {"jsonrpc": "2.0", "id": 1, "method": "tools/list", "params": {"query": "read my gmail"}},
        authenticated_device_id="host_windows_pc",
    )["result"]["tools"]
    gmail_names = {t["name"] for t in gmail_tools}
    assert "read_latest_email" in gmail_names
    assert len(gmail_tools) < 30

    # 2. Companion authenticated_device_id hides restricted desktop/owner tools in tools/list
    comp_list = mcp_server.handle_request(
        {"jsonrpc": "2.0", "id": 2, "method": "tools/list"},
        authenticated_device_id="mcp_comp_01",
    )["result"]["tools"]
    comp_names = {t["name"] for t in comp_list}
    assert "list_tasks" in comp_names
    assert "delete_file_or_folder" not in comp_names
    assert "lock_device" not in comp_names

    # Calling filtered tool directly still blocked by central ToolRegistry
    call_blocked = mcp_server.handle_request(
        {"jsonrpc": "2.0", "id": 3, "method": "tools/call", "params": {"name": "delete_file_or_folder", "arguments": {"path": "tmp.txt"}}},
        authenticated_device_id="mcp_comp_01",
    )["result"]
    assert call_blocked["isError"] is True
    assert call_blocked["executionStatus"] == "BLOCKED"

    # 3. MCP tools/call supports idempotency_key cleanly
    m1 = mcp_server.handle_request({
        "jsonrpc": "2.0",
        "id": 4,
        "method": "tools/call",
        "params": {"name": "create_task", "arguments": {"title": "MCP Idem Task"}, "idempotency_key": "mcp-idem-1"},
    })["result"]
    m2 = mcp_server.handle_request({
        "jsonrpc": "2.0",
        "id": 5,
        "method": "tools/call",
        "params": {"name": "create_task", "arguments": {"title": "MCP Idem Task"}, "idempotency_key": "mcp-idem-1"},
    })["result"]
    assert m1["isError"] is False and m2["isError"] is False
    with get_db_context() as db:
        assert db.query(TaskItem).filter(TaskItem.title == "MCP Idem Task").count() == 1
