"""Phase 2.4 Stage 3 tests: SQLite checkpoint persistence, corruption quarantine, crash recovery, and idempotency reconciliation."""
import json
import sqlite3
import time
from types import SimpleNamespace
from unittest.mock import patch

from fastapi.testclient import TestClient
from pydantic import BaseModel
from sqlalchemy import create_engine

from app.agent.agent import AgentResponse, DadusAgent
from app.agent.cognitive_executive import (
    CognitiveExecutive,
    MAX_PLAN_JSON_BYTES,
    MAX_STEP_STATES_JSON_BYTES,
    SUPPORTED_CHECKPOINT_SCHEMA_VERSION,
    StepSideEffectClass,
    cognitive_executive,
)
from app.agent.planner import ExecutionPlan, PlanStep
from app.agent.state import AgentSessionState, TurnState
from app.api.server import app
from app.config.settings import settings
from app.database.database import get_db_context, init_db
from app.database.models import (
    ExecutionCheckpointRecord,
    ExecutionIdempotencyRecord,
    PendingConfirmationRecord,
    Reminder,
    SessionRecord,
)
from app.security.confirmations import confirmation_manager
from app.tools.base import BaseTool, ExecutionStatus, PermissionLevel, ToolResult
from app.tools.registry import claim_idempotency_record, finalize_idempotency_record, tool_registry


def test_sqlite_checkpoint_creation_and_update_across_steps(monkeypatch):
    monkeypatch.setattr(settings, "ENABLE_RESUMABLE_EXECUTIVE", True)
    exec_inst = CognitiveExecutive()
    agent = DadusAgent()
    sess = agent.get_or_create_session("p24_s3_steps")

    observed_db_snapshots = []
    orig_exec = tool_registry.execute_tool

    def spy_exec(name, arguments, **kwargs):
        # Verify the "executing" checkpoint row was committed to SQLite BEFORE tool execution begins
        with get_db_context() as db:
            row = db.query(ExecutionCheckpointRecord).filter(
                ExecutionCheckpointRecord.session_id == "p24_s3_steps"
            ).first()
            assert row is not None
            observed_db_snapshots.append((name, row.status, row.current_step_index, row.version, json.loads(row.completed_steps_json)))
        return orig_exec(name, arguments, **kwargs)

    plan = ExecutionPlan(
        goal="check time then list tasks",
        explanation="Two-step check",
        steps=[
            PlanStep(step_number=1, tool_name="get_current_time", arguments={}, description="Check time"),
            PlanStep(step_number=2, tool_name="list_tasks", arguments={}, description="List tasks"),
        ],
    )
    with patch.object(tool_registry, "execute_tool", side_effect=spy_exec):
        resp = exec_inst.run_planned_workflow(plan=plan, user_input="check time and list tasks", session=sess, response_cls=AgentResponse)

    assert resp.status == TurnState.DONE.value
    plan_id = resp.tool_result["plan_id"]
    assert len(observed_db_snapshots) == 2
    assert observed_db_snapshots[0][0] == "get_current_time"
    assert observed_db_snapshots[0][1] == TurnState.EXECUTING.value
    assert observed_db_snapshots[0][2] == 0
    assert observed_db_snapshots[0][4] == []
    assert observed_db_snapshots[1][0] == "list_tasks"
    assert observed_db_snapshots[1][2] == 1
    assert observed_db_snapshots[1][4] == [1]

    with get_db_context() as db:
        final_row = db.query(ExecutionCheckpointRecord).filter(ExecutionCheckpointRecord.plan_id == plan_id).first()
        assert final_row is not None
        assert final_row.status == TurnState.DONE.value
        assert json.loads(final_row.completed_steps_json) == [1, 2]
        assert final_row.version > observed_db_snapshots[1][3]
        assert final_row.quarantined is False


def test_restoration_with_fresh_executive_and_fresh_db_session(monkeypatch):
    monkeypatch.setattr(settings, "ENABLE_RESUMABLE_EXECUTIVE", True)
    exec_one = CognitiveExecutive()
    sess = AgentSessionState(session_id="p24_s3_fresh_restore", owner_device_id="host_windows_pc")
    plan = ExecutionPlan(
        goal="check status then delete temp file",
        explanation="Plan",
        steps=[
            PlanStep(step_number=1, tool_name="get_system_status", arguments={}, description="Status"),
            PlanStep(step_number=2, tool_name="delete_file_or_folder", arguments={"path": "C:\\temp\\stage3.txt"}, description="Delete"),
        ],
    )
    resp = exec_one.run_planned_workflow(
        plan=plan, user_input="status then delete", session=sess, response_cls=AgentResponse, device_id="host_windows_pc"
    )
    assert resp.status == TurnState.WAITING_CONFIRMATION.value
    plan_id = sess.active_plan_id
    conf_id = resp.confirmation_id
    assert plan_id and conf_id

    # Simulate fresh process: brand-new CognitiveExecutive instance (empty in-memory cache) + fresh SQLite query
    exec_two = CognitiveExecutive()
    loaded = exec_two.get_checkpoint(plan_id)
    assert loaded is not None
    assert loaded.plan_id == plan_id
    assert loaded.status == TurnState.WAITING_CONFIRMATION.value
    assert loaded.completed_step_ids == [1]
    assert loaded.current_step_index == 1
    assert loaded.pending_confirmation_id == conf_id
    assert loaded.steps[0].status == "completed"
    assert loaded.steps[1].status == "waiting_confirmation"

    fresh_sess = AgentSessionState(session_id="p24_s3_fresh_restore")
    recovered = exec_two.recover(plan_id, fresh_sess)
    assert recovered is not None
    assert recovered.status == TurnState.WAITING_CONFIRMATION.value
    assert fresh_sess.active_plan_id == plan_id
    assert fresh_sess.pending_confirmation_id == conf_id

    # Ownership check rejects wrong session
    wrong_sess = AgentSessionState(session_id="p24_s3_other_session")
    assert exec_two.recover(plan_id, wrong_sess) is None


def test_corrupted_json_and_incompatible_version_quarantined_without_crash(monkeypatch):
    monkeypatch.setattr(settings, "ENABLE_RESUMABLE_EXECUTIVE", True)
    now = time.time()
    with get_db_context() as db:
        db.add(ExecutionCheckpointRecord(
            plan_id="plan_corrupt_json",
            session_id="p24_s3_corrupt",
            status=TurnState.EXECUTING.value,
            current_step_index=0,
            plan_json="{broken json",
            completed_steps_json="[]",
            step_states_json="[]",
            schema_version=SUPPORTED_CHECKPOINT_SCHEMA_VERSION,
            created_at=now,
            updated_at=now,
        ))
        db.add(ExecutionCheckpointRecord(
            plan_id="plan_bad_version",
            session_id="p24_s3_corrupt",
            status=TurnState.PAUSED.value,
            current_step_index=0,
            plan_json=json.dumps({"schema_version": 99, "mode": "planned", "steps": []}),
            completed_steps_json="[]",
            step_states_json="[]",
            schema_version=99,
            created_at=now,
            updated_at=now,
        ))

    exec_inst = CognitiveExecutive()
    sess = AgentSessionState(session_id="p24_s3_corrupt")
    assert exec_inst.get_checkpoint("plan_corrupt_json") is None
    assert exec_inst.recover("plan_bad_version", sess) is None

    with get_db_context() as db:
        r1 = db.query(ExecutionCheckpointRecord).filter(ExecutionCheckpointRecord.plan_id == "plan_corrupt_json").first()
        r2 = db.query(ExecutionCheckpointRecord).filter(ExecutionCheckpointRecord.plan_id == "plan_bad_version").first()
        assert r1 is not None and r1.quarantined is True and r1.status == TurnState.ERROR.value
        assert r1.plan_json == "{broken json"  # forensic data preserved
        assert r2 is not None and r2.quarantined is True and "incompatible_schema_version" in (r2.quarantine_reason or "")


def test_interrupted_read_only_vs_non_idempotent_crash_reconciliation(monkeypatch):
    monkeypatch.setattr(settings, "ENABLE_RESUMABLE_EXECUTIVE", True)
    exec_inst = CognitiveExecutive()
    sess_ro = AgentSessionState(session_id="p24_s3_ro")
    sess_ext = AgentSessionState(session_id="p24_s3_ext")

    plan_ro = ExecutionPlan(
        goal="check time",
        explanation="Plan",
        steps=[PlanStep(step_number=1, tool_name="get_current_time", arguments={}, description="Time")],
    )
    cp_ro, err1 = exec_inst.start_plan(goal="check time", session=sess_ro, plan=plan_ro)
    assert err1 is None and cp_ro is not None
    cp_ro.status = TurnState.EXECUTING.value
    cp_ro.steps[0].status = "executing"
    cp_ro.steps[0].started_at = time.time()
    exec_inst.checkpoint(cp_ro)
    claim_idempotency_record(
        idempotency_key=cp_ro.steps[0].idempotency_key,
        session_id=sess_ro.session_id,
        device_id=None,
        scope_name="get_current_time",
        request_payload={},
    )

    plan_ext = ExecutionPlan(
        goal="send an update email",
        explanation="Plan",
        steps=[PlanStep(
            step_number=1,
            tool_name="send_email",
            arguments={"to": "boss@example.com", "subject": "Update", "body": "Hi"},
            description="Send email",
        )],
    )
    cp_ext, err2 = exec_inst.start_plan(goal="send an update email", session=sess_ext, plan=plan_ext)
    assert err2 is None and cp_ext is not None
    cp_ext.status = TurnState.EXECUTING.value
    cp_ext.steps[0].status = "executing"
    cp_ext.steps[0].started_at = time.time()
    exec_inst.checkpoint(cp_ext)
    claim_idempotency_record(
        idempotency_key=cp_ext.steps[0].idempotency_key,
        session_id=sess_ext.session_id,
        device_id=None,
        scope_name="send_email",
        request_payload=cp_ext.steps[0].arguments,
    )

    # Fresh executive after simulated crash
    restarted = CognitiveExecutive()
    with patch.object(tool_registry, "execute_tool", side_effect=AssertionError("Startup recovery must never execute tools")):
        summary = restarted.recover_unfinished_on_startup()

    assert summary["enabled"] is True
    assert summary["discovered"] == 2
    assert summary["recovered"] == 2
    assert summary["unknown_marked"] == 1

    # Read-only interrupted step resets safely to pending inside PAUSED plan
    cp_ro_after = restarted.get_checkpoint(cp_ro.plan_id, force_db=True)
    assert cp_ro_after is not None
    assert cp_ro_after.status == TurnState.PAUSED.value
    assert cp_ro_after.steps[0].status == "pending"

    # Non-idempotent interrupted step MUST become UNKNOWN and MUST NOT retry on resume
    cp_ext_after = restarted.get_checkpoint(cp_ext.plan_id, force_db=True)
    assert cp_ext_after is not None
    assert cp_ext_after.status == TurnState.UNKNOWN.value
    assert cp_ext_after.steps[0].status == "unknown"

    with patch.object(tool_registry, "execute_tool", side_effect=AssertionError("UNKNOWN external step must never auto-retry")):
        resumed_resp = restarted.resume(cp_ext_after, sess_ext, user_input="resume", response_cls=AgentResponse)
        assert resumed_resp.status == TurnState.UNKNOWN.value


def test_already_completed_step_reconciled_and_not_repeated(monkeypatch):
    monkeypatch.setattr(settings, "ENABLE_RESUMABLE_EXECUTIVE", True)
    exec_inst = CognitiveExecutive()
    sess = AgentSessionState(session_id="p24_s3_already_done")

    calls = {"send_email": 0, "time": 0}
    orig_exec = tool_registry.execute_tool

    plan = ExecutionPlan(
        goal="send email then check time",
        explanation="Plan",
        steps=[
            PlanStep(
                step_number=1,
                tool_name="send_email",
                arguments={"to": "team@example.com", "subject": "Report", "body": "Ready"},
                description="Send email",
            ),
            PlanStep(step_number=2, tool_name="get_current_time", arguments={}, description="Check time"),
        ],
    )
    cp, err = exec_inst.start_plan(goal="send email then check time", session=sess, plan=plan)
    assert err is None and cp is not None

    # Simulate crash AFTER idempotency recorded completion of step 1, BEFORE checkpoint updated current_step_index
    cp.status = TurnState.EXECUTING.value
    cp.steps[0].status = "executing"
    exec_inst.checkpoint(cp)
    rec_id, state, _ = claim_idempotency_record(
        idempotency_key=cp.steps[0].idempotency_key,
        session_id=sess.session_id,
        device_id=None,
        scope_name="send_email",
        request_payload=cp.steps[0].arguments,
    )
    assert state == "claimed" and rec_id is not None
    finalize_idempotency_record(
        rec_id=rec_id,
        success=True,
        execution_status="EXECUTED",
        payload_dict={
            "tool_name": "send_email",
            "success": True,
            "execution_status": "EXECUTED",
            "message": "Email sent cleanly.",
            "data": {"thread_id": "thr_999"},
        },
    )

    restarted = CognitiveExecutive()
    recovered = restarted.recover(cp.plan_id, sess)
    assert recovered is not None
    assert recovered.status == TurnState.PAUSED.value
    assert recovered.current_step_index == 1
    assert recovered.completed_step_ids == [1]
    assert recovered.steps[0].status == "completed"

    def spy_exec(name, arguments, **kwargs):
        if name == "send_email":
            calls["send_email"] += 1
        elif name == "get_current_time":
            calls["time"] += 1
        return orig_exec(name, arguments, **kwargs)

    with patch.object(tool_registry, "execute_tool", side_effect=spy_exec):
        res = restarted.resume(recovered, sess, user_input="continue", response_cls=AgentResponse)
        assert res.status == TurnState.DONE.value
        assert calls["send_email"] == 0
        assert calls["time"] == 1


def test_expired_confirmation_never_executes_automatically(monkeypatch):
    monkeypatch.setattr(settings, "ENABLE_RESUMABLE_EXECUTIVE", True)
    exec_inst = CognitiveExecutive()
    sess = AgentSessionState(session_id="p24_s3_expired_conf")

    plan = ExecutionPlan(
        goal="delete reminder cleanly",
        explanation="Plan",
        steps=[PlanStep(step_number=1, tool_name="delete_file_or_folder", arguments={"path": "C:\\temp\\exp.txt"}, description="Delete")],
    )
    cp, err = exec_inst.start_plan(goal="delete", session=sess, plan=plan)
    assert err is None and cp is not None

    pending = confirmation_manager.request_confirmation(
        tool_name="delete_file_or_folder",
        arguments={"path": "C:\\temp\\exp.txt"},
        prompt_message="Confirm delete?",
        session_id=sess.session_id,
        idempotency_key=cp.steps[0].idempotency_key,
    )
    exec_inst.pause(cp, sess, state=TurnState.WAITING_CONFIRMATION, confirmation_id=pending.id)

    # Expire confirmation directly in SQLite
    with get_db_context() as db:
        row = db.query(PendingConfirmationRecord).filter(PendingConfirmationRecord.action_id == pending.id).first()
        assert row is not None
        row.expires_at = time.time() - 30.0

    restarted = CognitiveExecutive()
    with patch.object(tool_registry, "execute_tool", side_effect=AssertionError("Expired confirmation must never execute")):
        summary = restarted.recover_unfinished_on_startup()

    assert summary["expired_confirmations"] == 1
    cp_after = restarted.get_checkpoint(cp.plan_id, force_db=True)
    assert cp_after is not None
    assert cp_after.status == TurnState.PAUSED.value
    assert cp_after.pending_confirmation_id is None
    assert "CONFIRMATION_EXPIRED" in (cp_after.last_error or "")


def test_startup_recovery_flag_disabled_and_server_lifespan(monkeypatch):
    monkeypatch.setattr(settings, "ENABLE_RESUMABLE_EXECUTIVE", False)
    exec_inst = CognitiveExecutive()
    sess = AgentSessionState(session_id="p24_s3_flag_off")
    plan = ExecutionPlan(goal="t", explanation="", steps=[PlanStep(step_number=1, tool_name="get_current_time", arguments={}, description="t")])
    cp, _ = exec_inst.start_plan(goal="t", session=sess, plan=plan)
    assert cp is not None
    cp.status = TurnState.EXECUTING.value
    cp.steps[0].status = "executing"
    exec_inst.checkpoint(cp)

    summary_off = cognitive_executive.recover_unfinished_on_startup()
    assert summary_off["enabled"] is False
    assert summary_off["discovered"] == 0
    assert cognitive_executive.get_checkpoint(cp.plan_id, force_db=True).status == TurnState.EXECUTING.value

    # Enable flag and verify FastAPI lifespan startup triggers recovery cleanly
    monkeypatch.setattr(settings, "ENABLE_RESUMABLE_EXECUTIVE", True)
    with TestClient(app):
        pass
    cp_after_boot = cognitive_executive.get_checkpoint(cp.plan_id, force_db=True)
    assert cp_after_boot is not None
    assert cp_after_boot.status == TurnState.PAUSED.value


def test_secret_redaction_and_bounded_checkpoint_sizes(monkeypatch):
    monkeypatch.setattr(settings, "ENABLE_RESUMABLE_EXECUTIVE", True)
    exec_inst = CognitiveExecutive()
    sess = AgentSessionState(session_id="p24_s3_secrets")

    huge_blob = "Authorization: Bearer super_secret_tok_987654 " + ("A" * 20000)
    plan = ExecutionPlan(
        goal="Process API key sk-live-secret999999999 " + ("G" * 2000),
        explanation="Exp " + ("E" * 2000),
        steps=[
            PlanStep(
                step_number=1,
                tool_name="search_web",
                arguments={
                    "query": "status check",
                    "api_key": "sk-secret-key-12345",
                    "password": "my-db-password",
                    "token": "ghp_secretToken12345",
                    "payload": huge_blob,
                },
                description="Search " + ("D" * 1000),
            )
        ],
    )
    cp, err = exec_inst.start_plan(goal=plan.goal, session=sess, plan=plan)
    assert err is None and cp is not None
    cp.context_refs = {"huge": {"raw": huge_blob}, **{f"k{i}": huge_blob for i in range(15)}}
    assert exec_inst.checkpoint(cp) is True

    with get_db_context() as db:
        row = db.query(ExecutionCheckpointRecord).filter(ExecutionCheckpointRecord.plan_id == cp.plan_id).first()
        assert row is not None
        assert len(row.plan_json) <= MAX_PLAN_JSON_BYTES
        assert len(row.step_states_json) <= MAX_STEP_STATES_JSON_BYTES
        combined = f"{row.plan_json} {row.step_states_json} {row.last_error or ''}"
        for leaked in ("sk-secret-key-12345", "my-db-password", "ghp_secretToken12345", "super_secret_tok_987654", "sk-live-secret999999999"):
            assert leaked not in combined


def test_additive_migration_preserves_existing_database_rows(tmp_path):
    legacy_db = tmp_path / "legacy_pre_stage3.db"
    conn = sqlite3.connect(str(legacy_db))
    conn.execute(
        "CREATE TABLE reminders (id INTEGER PRIMARY KEY AUTOINCREMENT, title VARCHAR(255) NOT NULL, "
        "target_time DATETIME NOT NULL, status VARCHAR(50), created_at DATETIME)"
    )
    conn.execute(
        "INSERT INTO reminders (title, target_time, status) VALUES ('Preserve me', '2026-12-31 10:00:00', 'pending')"
    )
    conn.execute(
        "CREATE TABLE sessions (session_id VARCHAR(100) PRIMARY KEY, state_json TEXT NOT NULL, created_at DATETIME, updated_at DATETIME)"
    )
    conn.execute(
        "INSERT INTO sessions (session_id, state_json) VALUES ('legacy_sess', '{\"session_id\": \"legacy_sess\"}')"
    )
    conn.commit()
    conn.close()

    legacy_engine = create_engine(f"sqlite:///{legacy_db}")
    try:
        init_db(target_engine=legacy_engine)
    finally:
        legacy_engine.dispose()

    conn2 = sqlite3.connect(str(legacy_db))
    tables = {r[0] for r in conn2.execute("SELECT name FROM sqlite_master WHERE type='table'").fetchall()}
    assert "execution_checkpoints" in tables
    rem = conn2.execute("SELECT title, status FROM reminders").fetchall()
    sess_cols = {r[1] for r in conn2.execute("PRAGMA table_info(sessions)").fetchall()}
    sess_rows = conn2.execute("SELECT session_id FROM sessions").fetchall()
    conn2.close()

    assert rem == [("Preserve me", "pending")]
    assert "owner_device_id" in sess_cols
    assert sess_rows == [("legacy_sess",)]


def test_startup_recovery_with_mixed_multiple_unfinished_checkpoints(monkeypatch):
    monkeypatch.setattr(settings, "ENABLE_RESUMABLE_EXECUTIVE", True)
    exec_inst = CognitiveExecutive()
    now = time.time()

    # 1. Malformed checkpoint row that must be quarantined without breaking other rows
    with get_db_context() as db:
        db.add(ExecutionCheckpointRecord(
            plan_id="plan_mixed_corrupt",
            session_id="p24_s3_mixed_1",
            status=TurnState.EXECUTING.value,
            current_step_index=0,
            plan_json="not-json",
            completed_steps_json="[]",
            step_states_json="[]",
            schema_version=SUPPORTED_CHECKPOINT_SCHEMA_VERSION,
            created_at=now,
            updated_at=now,
        ))

    # 2. Active valid non-expired confirmation checkpoint -> stays WAITING_CONFIRMATION
    s2 = AgentSessionState(session_id="p24_s3_mixed_2")
    p2 = ExecutionPlan(goal="del", explanation="", steps=[PlanStep(step_number=1, tool_name="delete_file_or_folder", arguments={"path": "C:\\temp\\a.txt"}, description="del")])
    cp2, _ = exec_inst.start_plan(goal="del", session=s2, plan=p2)
    act2 = confirmation_manager.request_confirmation("delete_file_or_folder", {"path": "C:\\temp\\a.txt"}, "Delete?", session_id=s2.session_id)
    exec_inst.pause(cp2, s2, state=TurnState.WAITING_CONFIRMATION, confirmation_id=act2.id)

    # 3. Single-step planned run whose idempotency already completed before crash -> DONE
    s3 = AgentSessionState(session_id="p24_s3_mixed_3")
    p3 = ExecutionPlan(goal="time", explanation="", steps=[PlanStep(step_number=1, tool_name="get_current_time", arguments={}, description="time")])
    cp3, _ = exec_inst.start_plan(goal="time", session=s3, plan=p3)
    cp3.status = TurnState.EXECUTING.value
    cp3.steps[0].status = "executing"
    exec_inst.checkpoint(cp3)
    rec3, _, _ = claim_idempotency_record(
        idempotency_key=cp3.steps[0].idempotency_key,
        session_id=s3.session_id,
        device_id=None,
        scope_name="get_current_time",
        request_payload={},
    )
    finalize_idempotency_record(
        rec_id=rec3,
        success=True,
        execution_status="VERIFIED",
        payload_dict={"tool_name": "get_current_time", "success": True, "execution_status": "VERIFIED", "message": "10:00 AM", "data": {}},
    )

    restarted = CognitiveExecutive()
    with patch.object(tool_registry, "execute_tool", side_effect=AssertionError("Startup recovery must never execute tools")):
        summary = restarted.recover_unfinished_on_startup()

    assert summary["discovered"] == 3
    assert summary["quarantined"] == 1
    assert summary["finished_reconciled"] == 1
    assert restarted.get_checkpoint("plan_mixed_corrupt", force_db=True) is None
    assert restarted.get_checkpoint(cp2.plan_id, force_db=True).status == TurnState.WAITING_CONFIRMATION.value
    assert restarted.get_checkpoint(cp3.plan_id, force_db=True).status == TurnState.DONE.value

