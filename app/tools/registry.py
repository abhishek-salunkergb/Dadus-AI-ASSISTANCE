"""Central tool registry for DADUS.
Manages tool discovery, schema generation, permission enforcement, and execution.
"""
from dataclasses import dataclass
from typing import Dict, Any, Optional, List, Type, Tuple, Iterable
import hashlib
import logging
import json
import re
import threading
import time
from pydantic import ValidationError
from app.tools.base import BaseTool, ToolResult, ExecutionStatus
from app.security.permissions import PermissionLevel, SecurityInspector
from app.security.confirmations import confirmation_manager
from app.database.database import get_db_context
from app.database.models import AuditLog, ExecutionIdempotencyRecord

logger = logging.getLogger("DADUS.ToolRegistry")

_CONFIRM_PREVIEW_SPEC: Dict[str, Tuple[Tuple[str, Any], ...]] = {
    "send_email": (("to", ""), ("cc", ""), ("bcc", ""), ("subject", ""), ("body", ""), ("thread_id", "")),
    "message_contact": (("app_name", "WhatsApp"), ("contact_name", ""), ("message_text", "")),
    "app_interact": (("app_name", ""), ("action", ""), ("target", ""), ("payload", "")),
    "create_document": (("filename", ""), ("directory", "documents"), ("overwrite", False)),
}
_CONFIRM_PREVIEW_KEYS: Dict[str, Dict[str, str]] = {
    "message_contact": {"app_name": "app", "contact_name": "to", "message_text": "message"},
}
_SIMPLE_CONFIRM_SPECS: Dict[str, Tuple[str, str, str]] = {
    "delete_file_or_folder": ("path", "the specified target", "Boss, this will permanently delete '{val}'. Should I continue?"),
    "delete_contact": ("contact_name_or_id", "that contact", "Boss, this will permanently delete contact '{val}'. Should I continue?"),
    "delete_task": ("task_id_or_title", "that task", "Boss, this will delete task '{val}'. Should I continue?"),
    "delete_reminder": ("reminder_id_or_title", "that reminder", "Boss, this will delete reminder '{val}'. Should I continue?"),
}


@dataclass
class _ExecCtx:
    """Internal per-call pipeline state flowing through ToolRegistry.execute_tool stages."""
    name: str
    arguments: Dict[str, Any]
    user_input: str
    bypass_confirmation: bool
    session_id: str
    device_id: Optional[str]
    idempotency_key: Optional[str]
    confirmation_id: Optional[str]
    session_context: Optional[Dict[str, Any]]
    tool: Optional[BaseTool] = None
    level: Optional[PermissionLevel] = None
    block_reason: Optional[str] = None
    confirm_prompt: Optional[str] = None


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
        session_context: Optional[Dict[str, Any]] = None,
    ) -> ToolResult:
        """Central mandatory security and execution gateway for all registered DADUS tools."""
        ctx = _ExecCtx(name, arguments, user_input, bypass_confirmation, session_id, device_id, idempotency_key, confirmation_id, session_context)
        if err := self._enforce_pre_execution_guards(ctx):
            return err
        if early := self._resolve_pre_confirmation_targets(ctx):
            return early
        if ctx.level == PermissionLevel.CONFIRMATION_REQUIRED and not ctx.bypass_confirmation:
            return self._gate_confirmation(ctx)
        validated_args, val_err = self._validate_schema_arguments(ctx)
        if val_err is not None or validated_args is None:
            return val_err  # type: ignore[return-value]
        return self._execute_validated_tool(ctx, validated_args)

    def _enforce_pre_execution_guards(self, ctx: _ExecCtx) -> Optional[ToolResult]:
        """Stage 1: Existence, financial safety, device RBAC, lock screen, and SecurityInspector."""
        tool = self.get_tool(ctx.name)
        if not tool:
            err_msg = f"Unknown tool: '{ctx.name}'"
            self._log_audit(ctx.user_input, ctx.name, ctx.arguments, "SAFE", "FAILED", err_msg)
            return ToolResult(tool_name=ctx.name, success=False, message=f"Boss, I don't know how to execute '{ctx.name}'.", error=err_msg)
        ctx.tool = tool

        from app.security.financial_guard import inspect_tool_call_financial_policy, record_financial_block
        is_fin, fin_reason = inspect_tool_call_financial_policy(ctx.name, ctx.arguments, ctx.user_input)
        if is_fin:
            record_financial_block(f"tool_registry:{ctx.name}", f"{ctx.user_input} | args={ctx.arguments}")
            return ToolResult(tool_name=ctx.name, success=False, execution_status=ExecutionStatus.BLOCKED, message=fin_reason or "Boss, financial transactions are permanently blocked.", error="FINANCIAL_ACTION_PROHIBITED")

        from app.devices.device_manager import device_manager
        if not device_manager.can_device_execute_tool(ctx.device_id, ctx.name):
            self._log_audit(ctx.user_input, ctx.name, ctx.arguments, tool.permission_level.value, "BLOCKED", f"Unauthorized device '{ctx.device_id}' for '{ctx.name}'", device_id=ctx.device_id)
            return ToolResult(tool_name=ctx.name, success=False, execution_status=ExecutionStatus.BLOCKED, message=f"Boss, device '{ctx.device_id}' is not authorized to execute '{ctx.name}'.", error="DEVICE_UNAUTHORIZED")

        from app.security.lock_screen import check_lock_screen_restriction
        if lock_refusal := check_lock_screen_restriction(ctx.name):
            self._log_audit(ctx.user_input, ctx.name, ctx.arguments, tool.permission_level.value, "BLOCKED", lock_refusal, device_id=ctx.device_id)
            return ToolResult(tool_name=ctx.name, success=False, execution_status=ExecutionStatus.BLOCKED, message=lock_refusal, error="LOCK_SCREEN_RESTRICTED")

        ctx.level, ctx.block_reason = SecurityInspector.evaluate_tool_permission(tool_name=ctx.name, base_level=tool.permission_level, arguments=ctx.arguments, user_input=ctx.user_input)
        if ctx.level == PermissionLevel.RESTRICTED:
            self._log_audit(ctx.user_input, ctx.name, ctx.arguments, ctx.level.value, "BLOCKED", ctx.block_reason, device_id=ctx.device_id)
            return ToolResult(tool_name=ctx.name, success=False, execution_status=ExecutionStatus.BLOCKED, message=ctx.block_reason or "Boss, this operation is restricted for security reasons.", error="RESTRICTED_OPERATION")
        return None

    def _resolve_pre_confirmation_targets(self, ctx: _ExecCtx) -> Optional[ToolResult]:
        """Stage 2: Pre-confirmation disambiguation and target normalization."""
        need_confirm = not ctx.bypass_confirmation and ctx.level == PermissionLevel.CONFIRMATION_REQUIRED
        if ctx.name == "delete_contact" and need_confirm:
            q_contact = str(ctx.arguments.get("contact_name_or_id") or "").strip()
            if q_contact and not q_contact.isdigit():
                from app.tools.contacts import find_matching_contacts
                matches = find_matching_contacts(q_contact)
                pool = [m for m in matches if m.name.strip().lower() == q_contact.lower()] or matches
                if len(pool) > 1:
                    opts = [f"{m.id}: {m.name} ({m.phone or m.email or 'no details'})" for m in pool[:6]]
                    return ToolResult(tool_name=ctx.name, success=False, execution_status=ExecutionStatus.ACCEPTED, message=f"Boss, multiple contacts match '{q_contact}'. Which one should I delete? {', '.join(opts)}", needs_clarification=True, clarification_type="contact_delete_choice", options=opts)

        if ctx.name in ("delete_task", "delete_reminder") and need_confirm:
            resolved_args, early_res, ctx.confirm_prompt = self._resolve_deletable_record(ctx.name, ctx.arguments, ctx.user_input, ctx.device_id)
            if early_res is not None:
                return early_res
            if resolved_args is not None:
                ctx.arguments = resolved_args

        if ctx.name == "create_document" and need_confirm:
            from app.tools.files import CreateDocumentTool
            tpath, _, _ = CreateDocumentTool.resolve_target_path(str(ctx.arguments.get("filename") or "Summary_Document"), ctx.arguments.get("directory"), ctx.arguments.get("format"))
            ctx.arguments = {**ctx.arguments, "overwrite": True}
            if tpath:
                ctx.confirm_prompt = f"Boss, '{tpath}' already exists. Should I overwrite it with the new document?"

        if ctx.name == "find_contact" and not ctx.arguments.get("app_name"):
            from app.platform.drivers.broker import app_capability_broker
            inferred, _ = app_capability_broker.infer_explicit_app_from_text(ctx.user_input)
            if not inferred and ctx.session_context and isinstance(ctx.session_context.get("active_messaging_app"), str):
                inferred = ctx.session_context["active_messaging_app"]
            if inferred:
                ctx.arguments = {**ctx.arguments, "app_name": inferred}

        if ctx.name == "message_contact" and not ctx.bypass_confirmation:
            resolved_args, early_res, msg_prompt, force_confirm = self._resolve_message_target(
                ctx.arguments, user_input=ctx.user_input, session_id=ctx.session_id, device_id=ctx.device_id, session_context=ctx.session_context,
            )
            if early_res is not None:
                return early_res
            if resolved_args is not None:
                ctx.arguments = resolved_args
            if msg_prompt:
                ctx.confirm_prompt = msg_prompt
            if force_confirm:
                ctx.level = PermissionLevel.CONFIRMATION_REQUIRED
        return None

    def _gate_confirmation(self, ctx: _ExecCtx) -> ToolResult:
        """Stage 3: Persist pending confirmation and build sanitized preview payload."""
        prompt = ctx.confirm_prompt or (ctx.block_reason if ctx.name == "cancel_alarm" and ctx.block_reason else self._build_confirmation_prompt(ctx.name, ctx.arguments))
        pending = confirmation_manager.request_confirmation(
            tool_name=ctx.name, arguments=ctx.arguments, prompt_message=prompt,
            session_id=ctx.session_id, device_id=ctx.device_id, idempotency_key=ctx.idempotency_key,
        )
        self._log_audit(ctx.user_input, ctx.name, ctx.arguments, ctx.level.value, "CONFIRMATION_REQUIRED", f"Pending ID: {pending.id}", device_id=ctx.device_id)
        return ToolResult(tool_name=ctx.name, success=False, execution_status=ExecutionStatus.REQUIRES_CONFIRMATION, message=prompt, data=self._build_confirmation_preview(ctx.name, ctx.arguments), confirmation_required=True, confirmation_id=pending.id)

    @staticmethod
    def _build_confirmation_preview(name: str, arguments: Dict[str, Any]) -> Optional[Dict[str, Any]]:
        """Build safe UI confirmation preview metadata from declarative field specs."""
        spec = _CONFIRM_PREVIEW_SPEC.get(name)
        if not spec:
            return None
        rename = _CONFIRM_PREVIEW_KEYS.get(name, {})
        preview = {
            rename.get(key, key): (bool(arguments.get(key, default)) if isinstance(default, bool) else (arguments.get(key) or default))
            for key, default in spec
        }
        return {"preview": preview}

    def _validate_schema_arguments(self, ctx: _ExecCtx) -> Tuple[Optional[Dict[str, Any]], Optional[ToolResult]]:
        """Stage 4: Validate tool inputs against Pydantic schema before idempotency claim."""
        try:
            return ctx.tool.args_schema(**ctx.arguments).model_dump(), None  # type: ignore[union-attr]
        except ValidationError as val_err:
            err_str = str(val_err)
            self._log_audit(ctx.user_input, ctx.name, ctx.arguments, ctx.level.value, "FAILED", err_str, device_id=ctx.device_id)
            return None, ToolResult(tool_name=ctx.name, success=False, execution_status=ExecutionStatus.FAILED, message="Boss, the arguments for that command were invalid.", error=err_str)

    def _execute_validated_tool(self, ctx: _ExecCtx, validated_args: Dict[str, Any]) -> ToolResult:
        """Stage 5: Claim/replay idempotency, invoke tool.execute(), and finalize audit/confirmation state."""
        eff_idem = (ctx.idempotency_key or "").strip() or (f"confirm:{ctx.confirmation_id}" if ctx.confirmation_id else "")
        idem_rec_id: Optional[str] = None
        if eff_idem:
            idem_rec_id, replay = self._claim_or_replay_idempotency(
                idempotency_key=eff_idem, session_id=ctx.session_id or "default_session", device_id=ctx.device_id,
                tool_name=ctx.name, validated_args=validated_args, permission_level=ctx.level.value,
                user_input=ctx.user_input, confirmation_id=ctx.confirmation_id,
            )
            if replay is not None:
                return replay

        try:
            result = ctx.tool.execute(**validated_args)  # type: ignore[union-attr]
            status_str = result.execution_status.value if getattr(result, "execution_status", None) else ("SUCCESS" if result.success else "FAILED")
            if idem_rec_id:
                self._finalize_idempotency(idem_rec_id, result)
            self._log_audit(ctx.user_input, ctx.name, validated_args, ctx.level.value, status_str, result.message or result.error, device_id=ctx.device_id)
            if ctx.confirmation_id:
                confirmation_manager.mark_executed(ctx.confirmation_id, success=bool(result.success))
            return result
        except Exception as exc:
            logger.exception(f"Unexpected error executing tool '{ctx.name}': {exc}")
            err_desc = f"{type(exc).__name__}: {exc}"
            err_res = ToolResult(tool_name=ctx.name, success=False, execution_status=ExecutionStatus.FAILED, message=f"Boss, an unexpected error occurred while executing {ctx.name}.", error=err_desc)
            if idem_rec_id:
                self._finalize_idempotency(idem_rec_id, err_res)
            self._log_audit(ctx.user_input, ctx.name, validated_args, ctx.level.value, "FAILED", err_desc, device_id=ctx.device_id)
            if ctx.confirmation_id:
                confirmation_manager.mark_executed(ctx.confirmation_id, success=False)
            return err_res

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
        if spec := _SIMPLE_CONFIRM_SPECS.get(tool_name):
            key, default, tmpl = spec
            return tmpl.format(val=args.get(key, default))
        if tool_name == "clean_logs":
            return "Boss, this will inspect and clean eligible log files while strictly protecting security audit records. Should I proceed?"
        if tool_name == "send_email":
            cc_line = f"\nCC: {args['cc']}" if args.get("cc") else ""
            bcc_line = f"\nBCC: {args['bcc']}" if args.get("bcc") else ""
            return f"Boss, please confirm sending this email:\nTo: {args.get('to', 'recipient')}{cc_line}{bcc_line}\nSubject: {args.get('subject', '(no subject)')}\n\nBody:\n{args.get('body', '')}"
        if tool_name == "message_contact":
            return f"Boss, please confirm sending this {args.get('app_name') or 'Messaging App'} message:\nTo: {args.get('contact_name', 'recipient')}\nMessage: {args.get('message_text') or ''}"
        if tool_name == "app_interact":
            pay_note = f"\nContent: {args['payload']}" if args.get("payload") else ""
            return f"Boss, please confirm '{args.get('action', 'interact')}' on {args.get('app_name', 'Application')} ({args.get('target') or 'main window'}).{pay_note}"
        return f"Boss, executing '{tool_name}' requires your confirmation. Should I continue?"

    def _resolve_message_target(
        self,
        arguments: Dict[str, Any],
        *,
        user_input: str,
        session_id: Optional[str],
        device_id: Optional[str],
        session_context: Optional[Dict[str, Any]] = None,
    ) -> Tuple[Optional[Dict[str, Any]], Optional[ToolResult], Optional[str], bool]:
        """Resolve messaging app + in-app recipient BEFORE issuing send confirmation."""
        c_name = str(arguments.get("contact_name") or "").strip()
        if not c_name:
            return None, None, None, False

        msg_text = arguments.get("message_text")
        from app.platform.drivers.broker import app_capability_broker

        req_app = arguments.get("app_name")
        explicit_app = bool(arguments.get("explicit_app", False))
        if not req_app:
            inferred_app, inferred_exp = app_capability_broker.infer_explicit_app_from_text(user_input)
            if inferred_app:
                req_app = inferred_app
                explicit_app = explicit_app or inferred_exp

        prep = app_capability_broker.prepare_message(
            contact_name=c_name,
            message_text=msg_text,
            app_name=req_app,
            explicit_app=explicit_app,
            selected_contact_id=arguments.get("selected_contact_id"),
            session_context=session_context,
        )
        action = prep.get("action")
        if action == "clarify":
            if prep.get("app_id"):
                arguments["app_name"] = prep["app_id"]
                arguments["explicit_app"] = True
            return None, ToolResult(
                tool_name="message_contact",
                success=False,
                execution_status=ExecutionStatus.ACCEPTED,
                message=prep.get("message") or "Boss, please clarify.",
                data={"app_id": prep.get("app_id"), "explicit_app": bool(prep.get("app_id"))} if prep.get("app_id") else None,
                needs_clarification=True,
                clarification_type=prep.get("clarification_type") or "contact_choice",
                options=prep.get("options") or [],
            ), None, False

        if action == "error":
            err = prep.get("error") or "MESSAGE_RESOLUTION_FAILED"
            status = ExecutionStatus.UNSUPPORTED if "UNSUPPORTED" in err else ExecutionStatus.FAILED
            self._log_audit(user_input, "message_contact", arguments, "SAFE", status.value, err, device_id=device_id)
            return None, ToolResult(
                tool_name="message_contact",
                success=False,
                execution_status=status,
                message=prep.get("message") or "Boss, I couldn't resolve that messaging target.",
                error=err,
            ), None, False

        if action == "ready_confirm":
            cand = prep["candidate"]
            updated = dict(arguments)
            updated["app_name"] = prep["app_id"]
            updated["explicit_app"] = True
            updated["contact_name"] = cand.display_name
            updated["selected_contact_id"] = cand.entity_id
            updated["message_text"] = prep["message_text"]
            updated["resolved_entity"] = cand.to_dict()
            if self._is_owner_explicit_direct_send(user_input, updated, device_id):
                logger.info(f"Owner explicitly ordered direct send via {prep['app_name']} -> '{cand.display_name}'; executing without duplicate prompt.")
                return updated, None, None, False
            prompt = (
                f"Boss, please confirm sending this {prep['app_name']} message:\n"
                f"App: {prep['app_name']}\n"
                f"To: {cand.display_name}"
                + (f" ({cand.secondary})" if cand.secondary else "")
                + f"\nMessage: {prep['message_text']}"
            )
            return updated, None, prompt, True

        return None, None, None, False

    @staticmethod
    def _is_owner_explicit_direct_send(
        user_input: str,
        arguments: Dict[str, Any],
        device_id: Optional[str],
    ) -> bool:
        """True only when an authenticated owner explicitly commands immediate send without review/prepare qualifiers."""
        if str(arguments.get("send_mode") or "auto").strip().lower() == "draft":
            return False
        if device_id is not None:
            from app.devices.device_manager import device_manager
            dev = device_manager.get_device(device_id)
            if not dev or dev.is_revoked or getattr(dev, "role", "companion") != "owner":
                return False

        low = (user_input or "").strip().lower()
        if not low:
            return False
        review_markers = (
            "prepare",
            "draft",
            "ask me",
            "ask before",
            "confirm",
            "without sending",
            "don't send",
            "do not send",
            "preview",
            "only check",
            "wait before",
        )
        if any(m in low for m in review_markers):
            return False
        return bool(re.search(r"\b(?:send|deliver)\b", low))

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
