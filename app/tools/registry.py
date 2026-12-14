"""Central tool registry for DADUS.
Manages tool discovery, schema generation, permission enforcement, and execution.
"""
from typing import Dict, Any, Optional, List, Type, Tuple, Iterable
import hashlib
import logging
import json
import threading
import time
from pydantic import ValidationError
from app.tools.base import BaseTool, ToolResult, ExecutionStatus
from app.security.permissions import PermissionLevel, SecurityInspector
from app.security.confirmations import confirmation_manager
from app.database.database import get_db_context
from app.database.models import AuditLog, ExecutionIdempotencyRecord

logger = logging.getLogger("DADUS.ToolRegistry")

class ToolRegistry:
    """Registry holding all registered tools and enforcing execution rules."""

    def __init__(self):
        self._tools: Dict[str, BaseTool] = {}
        self._idem_lock = threading.RLock()

    def register(self, tool: BaseTool) -> None:
        """Register a tool instance."""
        self._tools[tool.name] = tool
        logger.debug(f"Registered tool: {tool.name} (level: {tool.permission_level})")

    def get_tool(self, name: str) -> Optional[BaseTool]:
        """Get a registered tool by name."""
        return self._tools.get(name)

    def list_tools(self) -> List[BaseTool]:
        """List all registered tools."""
        return list(self._tools.values())

    def get_openai_tools(self) -> List[Dict[str, Any]]:
        """Return all tool schemas formatted for OpenAI tool calling."""
        return [t.to_openai_tool() for t in self._tools.values()]

    def select_tools(
        self,
        *,
        query: Optional[str] = None,
        session_context: Optional[Dict[str, Any]] = None,
        device_id: Optional[str] = None,
        domain: Optional[str] = None,
        recent_tool_names: Optional[Iterable[str]] = None,
        complexity: str = "standard",
        max_tools: int = 18,
        respect_runtime_state: bool = True,
    ) -> List[BaseTool]:
        """Select caller-eligible, domain-relevant tools cleanly."""
        from app.tools.selector import select_tools as _select_tools

        return _select_tools(
            list(self._tools.values()),
            query=query,
            session_context=session_context,
            device_id=device_id,
            domain=domain,
            recent_tool_names=recent_tool_names,
            complexity=complexity,
            max_tools=max_tools,
            respect_runtime_state=respect_runtime_state,
        )

    def select_openai_tools(
        self,
        *,
        query: Optional[str] = None,
        session_context: Optional[Dict[str, Any]] = None,
        device_id: Optional[str] = None,
        domain: Optional[str] = None,
        recent_tool_names: Optional[Iterable[str]] = None,
        complexity: str = "standard",
        max_tools: Optional[int] = None,
        respect_runtime_state: bool = True,
    ) -> List[Dict[str, Any]]:
        """Return dynamically pruned & caller-eligible OpenAI function schemas."""
        limit = max_tools if max_tools is not None else (24 if complexity == "complex" else 16)
        selected = self.select_tools(
            query=query,
            session_context=session_context,
            device_id=device_id,
            domain=domain,
            recent_tool_names=recent_tool_names,
            complexity=complexity,
            max_tools=limit,
            respect_runtime_state=respect_runtime_state,
        )
        return [t.to_openai_tool() for t in selected]

    def get_mcp_tools(
        self,
        *,
        device_id: Optional[str] = None,
        query: Optional[str] = None,
        domain: Optional[str] = None,
        max_tools: Optional[int] = None,
        respect_runtime_state: bool = True,
    ) -> List[Dict[str, Any]]:
        """Return MCP tool schemas filtered by caller permissions, runtime state, and optional domain/query hints."""
        if device_id is None and query is None and domain is None and not respect_runtime_state:
            return [t.to_mcp_tool() for t in self._tools.values()]
        limit = max_tools if max_tools is not None else 24
        selected = self.select_tools(
            query=query,
            device_id=device_id,
            domain=domain,
            max_tools=limit,
            respect_runtime_state=respect_runtime_state,
        )
        return [t.to_mcp_tool() for t in selected]

    def execute_tool(
        self,
        name: str,
        arguments: Dict[str, Any],
        user_input: str = "",
        bypass_confirmation: bool = False,
        session_id: str = "default_session",
        device_id: Optional[str] = None,
        idempotency_key: Optional[str] = None,
        confirmation_id: Optional[str] = None,
    ) -> ToolResult:
        """
        Validate permissions and execute a tool safely.
        Never executes restricted actions; routes confirmation-required actions
        through the confirmation manager.
        """
        tool = self.get_tool(name)
        if not tool:
            err_msg = f"Unknown tool: '{name}'"
            self._log_audit(user_input, name, arguments, "SAFE", "FAILED", err_msg)
            return ToolResult(
                tool_name=name,
                success=False,
                message=f"Boss, I don't know how to execute '{name}'.",
                error=err_msg
            )

        # -1. Permanent Financial-Action Policy (overrides LLM, planner, MCP, and device roles)
        from app.security.financial_guard import inspect_tool_call_financial_policy, record_financial_block
        is_fin_blocked, fin_reason = inspect_tool_call_financial_policy(name, arguments, user_input)
        if is_fin_blocked:
            record_financial_block(f"tool_registry:{name}", f"{user_input} | args={arguments}")
            return ToolResult(
                tool_name=name,
                success=False,
                execution_status=ExecutionStatus.BLOCKED,
                message=fin_reason or "Boss, financial transactions are permanently blocked.",
                error="FINANCIAL_ACTION_PROHIBITED"
            )

        # 0. Device Identity, Revocation & Capability Enforcement
        from app.devices.device_manager import device_manager
        if not device_manager.can_device_execute_tool(device_id, name):
            dev_reason = f"Device '{device_id}' is unknown, revoked, expired, or lacks capability/role for '{name}'."
            logger.warning(f"Tool execution BLOCKED by device security: {name} (device={device_id})")
            self._log_audit(user_input, name, arguments, tool.permission_level.value, "BLOCKED", dev_reason, device_id=device_id)
            return ToolResult(
                tool_name=name,
                success=False,
                execution_status=ExecutionStatus.BLOCKED,
                message=f"Boss, device '{device_id}' is not authorized to execute '{name}'.",
                error="DEVICE_UNAUTHORIZED"
            )

        # 0b. Central Windows Lock-Screen Restriction (enforced uniformly for ReAct, MCP, Planner, REST, and /api/confirm)
        from app.security.lock_screen import check_lock_screen_restriction
        lock_refusal = check_lock_screen_restriction(name)
        if lock_refusal:
            logger.warning(f"Tool execution BLOCKED by lock-screen restriction: {name} (device={device_id})")
            self._log_audit(user_input, name, arguments, tool.permission_level.value, "BLOCKED", lock_refusal, device_id=device_id)
            return ToolResult(
                tool_name=name,
                success=False,
                execution_status=ExecutionStatus.BLOCKED,
                message=lock_refusal,
                error="LOCK_SCREEN_RESTRICTED"
            )

        # 1. Security & Permission Evaluation
        effective_level, block_reason = SecurityInspector.evaluate_tool_permission(
            tool_name=name,
            base_level=tool.permission_level,
            arguments=arguments,
            user_input=user_input,
        )

        if effective_level == PermissionLevel.RESTRICTED:
            logger.warning(f"Tool execution BLOCKED by security: {name} (reason: {block_reason})")
            self._log_audit(user_input, name, arguments, effective_level.value, "BLOCKED", block_reason, device_id=device_id)
            return ToolResult(
                tool_name=name,
                success=False,
                execution_status=ExecutionStatus.BLOCKED,
                message=block_reason or "Boss, this operation is restricted for security reasons.",
                error="RESTRICTED_OPERATION"
            )

        # 2. Pre-confirmation disambiguation and exact target resolution for destructive targets
        confirm_prompt_override: Optional[str] = None
        if name == "delete_contact" and not bypass_confirmation and effective_level == PermissionLevel.CONFIRMATION_REQUIRED:
            q_contact = str(arguments.get("contact_name_or_id") or "").strip()
            if q_contact and not q_contact.isdigit():
                from app.tools.contacts import find_matching_contacts
                matches = find_matching_contacts(q_contact)
                exact = [m for m in matches if m.name.strip().lower() == q_contact.lower()]
                pool = exact or matches
                if len(pool) > 1:
                    opts = [f"{m.id}: {m.name} ({m.phone or m.email or 'no details'})" for m in pool[:6]]
                    return ToolResult(
                        tool_name=name,
                        success=False,
                        execution_status=ExecutionStatus.ACCEPTED,
                        message=f"Boss, multiple contacts match '{q_contact}'. Which one should I delete? {', '.join(opts)}",
                        needs_clarification=True,
                        clarification_type="contact_delete_choice",
                        options=opts,
                    )

        if name in ("delete_task", "delete_reminder") and not bypass_confirmation and effective_level == PermissionLevel.CONFIRMATION_REQUIRED:
            resolved_args, early_result, confirm_prompt_override = self._resolve_deletable_record(name, arguments, user_input, device_id)
            if early_result is not None:
                return early_result
            if resolved_args is not None:
                arguments = resolved_args

        # 2b. Confirmation Required check
        if effective_level == PermissionLevel.CONFIRMATION_REQUIRED and not bypass_confirmation:
            prompt = confirm_prompt_override or (
                block_reason if name == "cancel_alarm" and block_reason else self._build_confirmation_prompt(name, arguments)
            )
            pending_action = confirmation_manager.request_confirmation(
                tool_name=name,
                arguments=arguments,
                prompt_message=prompt,
                session_id=session_id,
                device_id=device_id,
                idempotency_key=idempotency_key,
            )
            self._log_audit(
                user_input, name, arguments, effective_level.value,
                "CONFIRMATION_REQUIRED", f"Pending ID: {pending_action.id}", device_id=device_id
            )
            extra_data = None
            if name == "send_email":
                extra_data = {
                    "preview": {
                        "to": arguments.get("to", ""),
                        "cc": arguments.get("cc") or "",
                        "bcc": arguments.get("bcc") or "",
                        "subject": arguments.get("subject", ""),
                        "body": arguments.get("body", ""),
                        "thread_id": arguments.get("thread_id") or "",
                    }
                }
            return ToolResult(
                tool_name=name,
                success=False,
                execution_status=ExecutionStatus.REQUIRES_CONFIRMATION,
                message=prompt,
                data=extra_data,
                confirmation_required=True,
                confirmation_id=pending_action.id
            )

        # 3. Validate Arguments against Pydantic Schema
        try:
            validated_args = tool.args_schema(**arguments).model_dump()
        except ValidationError as val_err:
            err_str = str(val_err)
            logger.error(f"Validation error executing {name}: {err_str}")
            self._log_audit(user_input, name, arguments, effective_level.value, "FAILED", err_str, device_id=device_id)
            return ToolResult(
                tool_name=name,
                success=False,
                execution_status=ExecutionStatus.FAILED,
                message="Boss, the arguments for that command were invalid.",
                error=err_str
            )

        # 3b. Execution idempotency check & atomic claim (only when key/confirmation supplied)
        effective_idem_key = (idempotency_key or "").strip() or (f"confirm:{confirmation_id}" if confirmation_id else "")
        idem_rec_id: Optional[str] = None
        if effective_idem_key:
            idem_rec_id, replay_or_conflict = self._claim_or_replay_idempotency(
                idempotency_key=effective_idem_key,
                session_id=session_id or "default_session",
                device_id=device_id,
                tool_name=name,
                validated_args=validated_args,
                permission_level=effective_level.value,
                user_input=user_input,
                confirmation_id=confirmation_id,
            )
            if replay_or_conflict is not None:
                return replay_or_conflict

        # 4. Execute tool
        try:
            result = tool.execute(**validated_args)
            status_str = result.execution_status.value if getattr(result, "execution_status", None) else ("SUCCESS" if result.success else "FAILED")
            if idem_rec_id:
                self._finalize_idempotency(idem_rec_id, result)
            self._log_audit(
                user_input, name, validated_args, effective_level.value,
                status_str, result.message or result.error, device_id=device_id
            )
            if confirmation_id:
                confirmation_manager.mark_executed(confirmation_id, success=bool(result.success))
            return result
        except Exception as exc:
            logger.exception(f"Unexpected error executing tool '{name}': {exc}")
            err_desc = f"{type(exc).__name__}: {str(exc)}"
            err_result = ToolResult(
                tool_name=name,
                success=False,
                execution_status=ExecutionStatus.FAILED,
                message=f"Boss, an unexpected error occurred while executing {name}.",
                error=err_desc
            )
            if idem_rec_id:
                self._finalize_idempotency(idem_rec_id, err_result)
            self._log_audit(user_input, name, validated_args, effective_level.value, "FAILED", err_desc, device_id=device_id)
            if confirmation_id:
                confirmation_manager.mark_executed(confirmation_id, success=False)
            return err_result

    def _claim_or_replay_idempotency(
        self,
        *,
        idempotency_key: str,
        session_id: str,
        device_id: Optional[str],
        tool_name: str,
        validated_args: Dict[str, Any],
        permission_level: str,
        user_input: str,
        confirmation_id: Optional[str],
    ) -> Tuple[Optional[str], Optional[ToolResult]]:
        rec_id, state, cached_dict = claim_idempotency_record(
            idempotency_key=idempotency_key,
            session_id=session_id,
            device_id=device_id,
            scope_name=tool_name,
            request_payload=validated_args,
        )
        if state == "conflict":
            conflict_msg = f"Boss, idempotency key '{idempotency_key}' was already used for different parameters on '{tool_name}'."
            self._log_audit(user_input, tool_name, validated_args, permission_level, "FAILED", "IDEMPOTENCY_CONFLICT", device_id=device_id)
            return None, ToolResult(
                tool_name=tool_name,
                success=False,
                execution_status=ExecutionStatus.FAILED,
                message=conflict_msg,
                error="IDEMPOTENCY_CONFLICT",
            )
        if state == "replay" and cached_dict:
            replayed = ToolResult.model_validate(cached_dict)
            if isinstance(replayed.data, dict):
                replayed.data = {**replayed.data, "idempotent_replay": True}
            elif replayed.data is None:
                replayed.data = {"idempotent_replay": True}
            self._log_audit(
                user_input, tool_name, validated_args, permission_level,
                "DEDUPLICATED", replayed.message, device_id=device_id
            )
            if confirmation_id:
                confirmation_manager.mark_executed(confirmation_id, success=bool(replayed.success))
            return None, replayed
        if state == "in_progress":
            return None, ToolResult(
                tool_name=tool_name,
                success=False,
                execution_status=ExecutionStatus.ACCEPTED,
                message=f"Boss, '{tool_name}' is already running for that request.",
                error="OPERATION_IN_PROGRESS",
            )
        return rec_id, None

    def _finalize_idempotency(self, rec_id: str, result: ToolResult) -> None:
        exec_val = result.execution_status.value if getattr(result, "execution_status", None) else ("EXECUTED" if result.success else "FAILED")
        finalize_idempotency_record(
            rec_id=rec_id,
            success=bool(result.success),
            execution_status=exec_val,
            payload_dict=result.to_dict(),
            clear_record=bool(result.needs_clarification or result.confirmation_required),
        )

    def _resolve_deletable_record(
        self,
        tool_name: str,
        arguments: Dict[str, Any],
        user_input: str,
        device_id: Optional[str],
    ) -> Tuple[Optional[Dict[str, Any]], Optional[ToolResult], Optional[str]]:
        """Resolve exact task/reminder target before confirmation; clarify ambiguous multi-matches."""
        from app.database.database import get_db_context
        from app.database.models import Reminder, TaskItem

        is_task = tool_name == "delete_task"
        arg_key = "task_id_or_title" if is_task else "reminder_id_or_title"
        kind_label = "task" if is_task else "reminder"
        clarify_type = "task_choice" if is_task else "reminder_choice"
        not_found_err = "TASK_NOT_FOUND" if is_task else "REMINDER_NOT_FOUND"
        model = TaskItem if is_task else Reminder
        query_val = str(arguments.get(arg_key) or "").strip()

        if not query_val:
            res = ToolResult(
                tool_name=tool_name,
                success=False,
                execution_status=ExecutionStatus.FAILED,
                message=f"Boss, please specify which {kind_label} to delete.",
                error="MISSING_IDENTIFIER" if not is_task else not_found_err,
            )
            self._log_audit(user_input, tool_name, arguments, PermissionLevel.CONFIRMATION_REQUIRED.value, "FAILED", res.message, device_id=device_id)
            return None, res, None

        with get_db_context() as db:
            target = None
            if query_val.isdigit():
                target = db.query(model).filter(model.id == int(query_val)).first()
            if not target:
                rows = db.query(model).order_by(model.id.desc()).all()
                exact = [r for r in rows if r.title.strip().lower() == query_val.lower()]
                if len(exact) > 1:
                    pool = exact
                elif len(exact) == 1:
                    pool = exact
                else:
                    pool = [r for r in rows if query_val.lower() in r.title.lower()]

                if len(pool) > 1:
                    opts = [f"{r.id}: {r.title}" for r in pool[:6]]
                    res = ToolResult(
                        tool_name=tool_name,
                        success=False,
                        execution_status=ExecutionStatus.ACCEPTED,
                        message=f"Boss, multiple {kind_label}s match '{query_val}'. Which one should I delete? {', '.join(opts)}",
                        needs_clarification=True,
                        clarification_type=clarify_type,
                        options=opts,
                    )
                    return None, res, None
                target = pool[0] if pool else None

            if not target:
                res = ToolResult(
                    tool_name=tool_name,
                    success=False,
                    execution_status=ExecutionStatus.FAILED,
                    message=f"Boss, I couldn't find any {kind_label} matching '{query_val}' to delete.",
                    error=not_found_err,
                )
                self._log_audit(user_input, tool_name, arguments, PermissionLevel.CONFIRMATION_REQUIRED.value, "FAILED", res.message, device_id=device_id)
                return None, res, None

            resolved_id = target.id
            resolved_title = target.title
            extra_detail = ""
            if not is_task and getattr(target, "target_time", None):
                extra_detail = f" scheduled for {target.target_time.strftime('%Y-%m-%d %I:%M %p')}"

        updated_args = dict(arguments)
        updated_args[arg_key] = str(resolved_id)
        prompt = f"Boss, this will permanently delete {kind_label} #{resolved_id}: '{resolved_title}'{extra_detail}. Should I continue?"
        return updated_args, None, prompt

    def _build_confirmation_prompt(self, tool_name: str, args: Dict[str, Any]) -> str:
        """Create a user-friendly confirmation question with exact target visibility."""
        if tool_name == "delete_file_or_folder":
            path = args.get("path", "the specified target")
            return f"Boss, this will permanently delete '{path}'. Should I continue?"
        if tool_name == "delete_contact":
            target = args.get("contact_name_or_id", "that contact")
            return f"Boss, this will permanently delete contact '{target}'. Should I continue?"
        if tool_name == "delete_task":
            target = args.get("task_id_or_title", "that task")
            return f"Boss, this will delete task '{target}'. Should I continue?"
        if tool_name == "delete_reminder":
            target = args.get("reminder_id_or_title", "that reminder")
            return f"Boss, this will delete reminder '{target}'. Should I continue?"
        if tool_name == "clean_logs":
            return "Boss, this will inspect and clean eligible log files while strictly protecting security audit records. Should I proceed?"
        if tool_name == "send_email":
            to = args.get("to", "recipient")
            cc = args.get("cc")
            bcc = args.get("bcc")
            subj = args.get("subject", "(no subject)")
            body = args.get("body", "")
            cc_line = f"\nCC: {cc}" if cc else ""
            bcc_line = f"\nBCC: {bcc}" if bcc else ""
            return (
                f"Boss, please confirm sending this email:\n"
                f"To: {to}{cc_line}{bcc_line}\n"
                f"Subject: {subj}\n\n"
                f"Body:\n{body}"
            )
        return f"Boss, executing '{tool_name}' requires your confirmation. Should I continue?"

    def _log_audit(
        self,
        user_input: str,
        tool_name: str,
        params: Dict[str, Any],
        permission_level: str,
        status: str,
        result_summary: Optional[str],
        device_id: Optional[str] = None,
    ) -> None:
        """Record structured audit entry in SQLite."""
        try:
            raw_in = f"[{device_id}] {user_input}" if (device_id and user_input) else (user_input or f"[{device_id or 'host'}]")
            clean_input = SecurityInspector.sanitize_log_message(raw_in)
            clean_params = SecurityInspector.sanitize_log_message(json.dumps(params))
            with get_db_context() as db:
                audit = AuditLog(
                    user_input=clean_input,
                    tool_name=tool_name,
                    parameters_json=clean_params,
                    permission_level=permission_level,
                    status=status,
                    result_summary=result_summary
                )
                db.add(audit)
        except Exception as ex:
            logger.error(f"Failed to write audit log: {ex}")


tool_registry = ToolRegistry()


_GLOBAL_IDEM_LOCK = threading.RLock()


def claim_idempotency_record(
    *,
    idempotency_key: str,
    session_id: str,
    device_id: Optional[str],
    scope_name: str,
    request_payload: Any,
    ttl_seconds: float = 86400.0,
) -> Tuple[Optional[str], str, Optional[Dict[str, Any]]]:
    """
    Atomically inspect or claim an execution idempotency record in SQLite.
    Returns (record_id, state, cached_payload) where state is:
    - 'claimed': caller may proceed to execute and must later call finalize_idempotency_record
    - 'replay': return cached_payload without re-executing side effects
    - 'conflict': idempotency_key reused for a different payload
    - 'in_progress': concurrent invocation already in flight
    - 'unavailable': DB unavailable, proceed safely without cache
    """
    scope_raw = f"{session_id}|{device_id or 'host'}|{scope_name}|{idempotency_key}"
    rec_id = hashlib.sha256(scope_raw.encode("utf-8")).hexdigest()
    req_hash = hashlib.sha256(json.dumps(request_payload, sort_keys=True, default=str).encode("utf-8")).hexdigest()
    now = time.time()
    with _GLOBAL_IDEM_LOCK:
        try:
            with get_db_context() as db:
                existing = db.query(ExecutionIdempotencyRecord).filter(
                    ExecutionIdempotencyRecord.record_id == rec_id
                ).first()
                if existing and existing.expires_at > now:
                    if existing.request_hash != req_hash:
                        return None, "conflict", None
                    if existing.status in ("completed", "blocked") and existing.result_json:
                        return rec_id, "replay", json.loads(existing.result_json)
                    if existing.status in ("in_progress", "unknown"):
                        return None, "in_progress", None
                    existing.status = "in_progress"
                    existing.updated_at = now
                    existing.expires_at = now + ttl_seconds
                elif existing:
                    existing.request_hash = req_hash
                    existing.status = "in_progress"
                    existing.result_json = None
                    existing.updated_at = now
                    existing.expires_at = now + ttl_seconds
                else:
                    db.add(ExecutionIdempotencyRecord(
                        record_id=rec_id,
                        idempotency_key=idempotency_key,
                        session_id=session_id,
                        device_id=device_id,
                        tool_name=scope_name,
                        request_hash=req_hash,
                        status="in_progress",
                        created_at=now,
                        updated_at=now,
                        expires_at=now + ttl_seconds,
                    ))
            return rec_id, "claimed", None
        except Exception as ex:
            logger.debug(f"Idempotency store unavailable, proceeding without cache: {ex}")
            return None, "unavailable", None


def finalize_idempotency_record(
    *,
    rec_id: Optional[str],
    success: bool,
    execution_status: str,
    payload_dict: Dict[str, Any],
    clear_record: bool = False,
) -> None:
    """Persist terminal outcome for a claimed idempotency record (failures remain retryable)."""
    if not rec_id:
        return
    now = time.time()
    with _GLOBAL_IDEM_LOCK:
        try:
            with get_db_context() as db:
                rec = db.query(ExecutionIdempotencyRecord).filter(
                    ExecutionIdempotencyRecord.record_id == rec_id
                ).first()
                if not rec:
                    return
                if clear_record:
                    db.delete(rec)
                    return
                if success:
                    rec.status = "completed"
                elif str(execution_status or "").upper() == "BLOCKED":
                    rec.status = "blocked"
                else:
                    rec.status = "failed"
                rec.result_json = json.dumps(payload_dict, default=str)
                rec.updated_at = now
        except Exception as ex:
            logger.debug(f"Failed finalizing idempotency record [{rec_id}]: {ex}")
