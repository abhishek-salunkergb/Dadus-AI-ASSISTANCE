"""Phase 2.4 Stage 2 unit tests: Core CognitiveExecutive lifecycle, flag gating, retries, and sanitization."""
from types import SimpleNamespace
from unittest.mock import patch
from pydantic import BaseModel

from app.agent.agent import AgentResponse, DadusAgent
from app.agent.cognitive_executive import (
    CognitiveExecutive,
    StepSideEffectClass,
    classify_tool_side_effects,
    cognitive_executive,
    sanitize_checkpoint_value,
)
from app.agent.llm_provider import llm_manager
from app.agent.metrics import routing_metrics
from app.agent.planner import ExecutionPlan, PlanStep, task_planner
from app.agent.state import TurnState
from app.config.settings import settings
from app.tools.base import BaseTool, ExecutionStatus, PermissionLevel, ToolResult
from app.tools.registry import tool_registry


def test_feature_flag_defaults_false_and_preserves_legacy_paths(monkeypatch):
    assert settings.ENABLE_RESUMABLE_EXECUTIVE is False
    routing_metrics.reset()
    agent = DadusAgent()

    with patch.object(cognitive_executive, "run_planned_workflow", side_effect=AssertionError("Executive must stay dormant when disabled")):
        resp = agent.process_input("What are my tasks and what time is it?", session_id="p24_s2_flag_off")
        assert resp.status == TurnState.DONE.value

    assert routing_metrics.snapshot()["executive_metrics"]["executive_runs"] == 0


def test_path_a_never_invokes_executive_or_llm_even_when_flag_enabled(monkeypatch):
    monkeypatch.setattr(settings, "ENABLE_RESUMABLE_EXECUTIVE", True)
    monkeypatch.setattr(settings, "OPENAI_API_KEY", "sk-test-p24-key-0001")
    routing_metrics.reset()
    agent = DadusAgent()

    with patch.object(llm_manager, "chat_completion", side_effect=AssertionError("Path A must skip LLM")), \
         patch.object(cognitive_executive, "start_plan", side_effect=AssertionError("Path A must skip CognitiveExecutive")):
        r = agent.process_input("What time is it?", session_id="p24_s2_path_a")
        assert r.status == TurnState.DONE.value
        assert r.tool_called == "get_current_time"

    assert routing_metrics.snapshot()["executive_metrics"]["executive_runs"] == 0


def test_cognitive_executive_planned_lifecycle_and_single_gateway(monkeypatch):
    monkeypatch.setattr(settings, "ENABLE_RESUMABLE_EXECUTIVE", True)
    routing_metrics.reset()
    agent = DadusAgent()

    called_through_registry = []
    orig_exec = tool_registry.execute_tool

    def spy_exec(name, arguments, **kwargs):
        called_through_registry.append((name, kwargs.get("idempotency_key")))
        return orig_exec(name, arguments, **kwargs)

    with patch.object(task_planner, "execute_plan", side_effect=AssertionError("TaskPlanner must not execute independently when executive enabled")), \
         patch.object(tool_registry, "execute_tool", side_effect=spy_exec):
        resp = agent.process_input("Check system status and then list my tasks", session_id="p24_s2_planned")
        assert resp.status == TurnState.DONE.value
        plan_id = resp.tool_result["plan_id"]
        assert plan_id.startswith("plan_")
        assert len(called_through_registry) == 2
        assert called_through_registry[0][1] == f"{plan_id}:step_0"
        assert called_through_registry[1][1] == f"{plan_id}:step_1"

        cp = cognitive_executive.get_checkpoint(plan_id)
        assert cp is not None
        assert cp.status == TurnState.DONE.value
        assert cp.completed_step_ids == [1, 2]
        assert agent.get_or_create_session("p24_s2_planned").active_plan_id is None

    assert routing_metrics.snapshot()["executive_metrics"]["executive_runs"] == 1


def test_cognitive_executive_adaptive_react_and_pauses(monkeypatch):
    monkeypatch.setattr(settings, "ENABLE_RESUMABLE_EXECUTIVE", True)
    monkeypatch.setattr(settings, "OPENAI_API_KEY", "sk-test-p24-key-0002")
    routing_metrics.reset()
    agent = DadusAgent()

    calls = {"n": 0}

    def fake_llm(messages, tools=None, backend_override=None):
        calls["n"] += 1
        if calls["n"] == 1:
            tc = SimpleNamespace(id="c1", function=SimpleNamespace(name="get_current_time", arguments="{}"))
            return SimpleNamespace(choices=[SimpleNamespace(message=SimpleNamespace(content="", tool_calls=[tc]))])
        if calls["n"] == 2:
            tc = SimpleNamespace(id="c2", function=SimpleNamespace(name="delete_file_or_folder", arguments='{"path": "C:\\\\temp\\\\demo_p24.txt"}'))
            return SimpleNamespace(choices=[SimpleNamespace(message=SimpleNamespace(content="", tool_calls=[tc]))])
        return SimpleNamespace(choices=[SimpleNamespace(message=SimpleNamespace(content="Done, boss.", tool_calls=None))])

    with patch.object(llm_manager, "chat_completion", side_effect=fake_llm):
        r = agent.process_input("Inspect time and remove temporary file demo_p24.txt carefully", session_id="p24_s2_react")
        assert r.status == TurnState.WAITING_CONFIRMATION.value
        assert r.needs_confirmation is True
        sess = agent.get_or_create_session("p24_s2_react")
        assert sess.active_plan_id is not None
        cp = cognitive_executive.get_checkpoint(sess.active_plan_id)
        assert cp is not None
        assert cp.mode == "adaptive"
        assert cp.status == TurnState.WAITING_CONFIRMATION.value
        assert cp.completed_step_ids == [1]
        assert cp.current_step_index == 1
        assert cp.pending_confirmation_id == r.confirmation_id


def test_cognitive_executive_bounded_retries_and_no_external_retry(monkeypatch):
    monkeypatch.setattr(settings, "ENABLE_RESUMABLE_EXECUTIVE", True)
    monkeypatch.setattr(settings, "EXECUTIVE_MAX_RETRIES_PER_STEP", 1)
    assert classify_tool_side_effects("send_email") == StepSideEffectClass.NON_IDEMPOTENT_EXTERNAL
    assert classify_tool_side_effects("search_files") == StepSideEffectClass.READ_ONLY

    # 1. Read-only / local_idempotent tool recovers in 1 retry
    flaky_calls = {"n": 0}

    class _Args(BaseModel):
        q: str = "x"

    class _ReadRetryTool(BaseTool):
        name = "_test_p24_read_flaky"
        description = "Read tool failing once"
        permission_level = PermissionLevel.SAFE
        args_schema = _Args

        def execute(self, q: str = "x") -> ToolResult:
            flaky_calls["n"] += 1
            if flaky_calls["n"] == 1:
                return ToolResult(tool_name=self.name, success=False, execution_status=ExecutionStatus.FAILED, message="io blip", error="TEMP_ERR")
            return ToolResult(tool_name=self.name, success=True, execution_status=ExecutionStatus.VERIFIED, message="recovered ok", data={"path": "C:\\temp\\ok.txt"})

    # Custom tool mapped to READ_ONLY inside test
    from app.agent import cognitive_executive as ce_mod
    ce_mod.TOOL_SIDE_EFFECT_MAP["_test_p24_read_flaky"] = StepSideEffectClass.READ_ONLY
    tool_registry.register(_ReadRetryTool())
    try:
        exec_inst = CognitiveExecutive()
        agent = DadusAgent()
        sess = agent.get_or_create_session("p24_s2_retry")
        plan = ExecutionPlan(
            goal="read flaky then get time",
            explanation="Plan:",
            steps=[
                PlanStep(step_number=1, tool_name="_test_p24_read_flaky", arguments={"q": "hi"}, description="step 1"),
                PlanStep(step_number=2, tool_name="get_current_time", arguments={}, description="step 2"),
            ],
        )
        resp = exec_inst.run_planned_workflow(plan=plan, user_input="run retry", session=sess, response_cls=AgentResponse)
        assert resp.status == TurnState.DONE.value
        assert flaky_calls["n"] == 2
        cp = exec_inst.get_checkpoint(resp.tool_result["plan_id"])
        assert cp.steps[0].retry_count == 1
        assert cp.completed_step_ids == [1, 2]
    finally:
        tool_registry._tools.pop("_test_p24_read_flaky", None)
        ce_mod.TOOL_SIDE_EFFECT_MAP.pop("_test_p24_read_flaky", None)

    # 2. Non-idempotent external side effect (draft_email) MUST NEVER auto-retry on failure
    ext_calls = {"n": 0}
    with patch("app.tools.gmail.DraftEmailTool.execute", side_effect=lambda **kw: (ext_calls.__setitem__("n", ext_calls["n"] + 1) or ToolResult(tool_name="draft_email", success=False, execution_status=ExecutionStatus.FAILED, message="network dropped", error="HTTP_502"))):
        exec_inst2 = CognitiveExecutive()
        agent2 = DadusAgent()
        sess2 = agent2.get_or_create_session("p24_s2_ext_no_retry")
        plan2 = ExecutionPlan(
            goal="draft email",
            explanation="Plan:",
            steps=[PlanStep(step_number=1, tool_name="draft_email", arguments={"to": "a@b.com", "subject": "Hi", "body": "Test"}, description="draft")],
        )
        resp2 = exec_inst2.run_planned_workflow(plan=plan2, user_input="draft email", session=sess2, response_cls=AgentResponse)
        assert resp2.status == TurnState.ERROR.value
        assert ext_calls["n"] == 1


def test_checkpoint_sanitization_redacts_secrets_and_financial_blocks(monkeypatch):
    monkeypatch.setattr(settings, "ENABLE_RESUMABLE_EXECUTIVE", True)
    sanitized = sanitize_checkpoint_value({
        "api_key": "sk-secret-123",
        "password": "my_password",
        "token": "Bearer abc.def.ghi",
        "note": "Authorization: Bearer supersecret999 and body " + ("x" * 400),
    })
    assert sanitized["api_key"] == "[REDACTED]"
    assert sanitized["password"] == "[REDACTED]"
    assert sanitized["token"] == "[REDACTED]"
    assert "supersecret999" not in sanitized["note"]
    assert len(sanitized["note"]) <= 240

    # Financial step inside multi-step plan blocked cleanly
    exec_inst = CognitiveExecutive()
    agent = DadusAgent()
    sess = agent.get_or_create_session("p24_s2_fin")
    bad_plan = ExecutionPlan(
        goal="check time then transfer money",
        explanation="Plan:",
        steps=[
            PlanStep(step_number=1, tool_name="get_current_time", arguments={}, description="time"),
            PlanStep(step_number=2, tool_name="open_browser", arguments={"url": "https://pay.google.com/send"}, description="pay"),
        ],
    )
    resp = exec_inst.run_planned_workflow(plan=bad_plan, user_input="check time then pay on gpay", session=sess, response_cls=AgentResponse)
    assert resp.status == TurnState.BLOCKED.value
    assert resp.execution_status == "BLOCKED"
