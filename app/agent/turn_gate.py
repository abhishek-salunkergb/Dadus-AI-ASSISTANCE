"""TurnStateGate: authoritative turn-state lifecycle, security pre-checks, and execution observation."""
import logging
import re
from typing import Any, Callable, Dict, List, Optional

from app.agent.clarification import ClarificationEngine
from app.agent.context import ContextResolver
from app.agent.state import AgentSessionState, PendingClarification, TurnExecutionPath, TurnState
from app.security.confirmations import confirmation_manager
from app.security.financial_guard import is_financial_transaction_text, record_financial_block
from app.security.lock_screen import check_lock_screen_restriction
from app.security.permissions import SecurityInspector
from app.tools.base import ToolResult
from app.tools.registry import tool_registry

logger = logging.getLogger("DADUS.TurnStateGate")

_NEG_CONFIRM_RE = re.compile(
    r"\b(?:no|nope|nah|cancel|stop|nevermind|never mind|abort|reject|decline|deny|refuse|negative|forget\s+it|don't|dont|do not|cannot|can't|cant|won't|wont|not now|skip)\b",
    re.IGNORECASE,
)
_AFF_CONFIRM_RE = re.compile(
    r"^\s*(?:yes|yeah|yep|yup|confirm|confirmed|proceed|sure|go ahead|do it|continue|okay|ok|approve|approved)"
    r"(?:[,\s]+(?:yes|confirm|confirmed|proceed|sure|go ahead|do it|continue|okay|ok|please|boss|dadus|now))*\s*[.!]?\s*$",
    re.IGNORECASE,
)
_CLARIFICATION_REDIRECT_RE = re.compile(
    r"^(?:actually|instead|wait|on\s+second\s+thought)[,\s]+.+",
    re.IGNORECASE,
)


class TurnStateGate:
    """Enforces authoritative turn-state transitions, security gates, pending states, and tool observation."""

    @staticmethod
    def transition(
        session: AgentSessionState,
        state: TurnState | str,
        *,
        execution_path: Optional[TurnExecutionPath | str] = None,
    ) -> str:
        val = state.value if isinstance(state, TurnState) else str(state)
        session.status = val
        if execution_path is not None:
            session.execution_path = execution_path.value if isinstance(execution_path, TurnExecutionPath) else str(execution_path)
        return val

    @staticmethod
    def classify_confirmation_reply(clean_text: str) -> Optional[bool]:
        """Word-boundary confirmation parser checking negation/cancellation BEFORE affirmative phrases."""
        lower = (clean_text or "").strip().lower()
        if not lower:
            return None
        if _NEG_CONFIRM_RE.search(lower):
            return False
        if _AFF_CONFIRM_RE.match(lower):
            return True
        return None

    @classmethod
    def check_security_gates(
        cls,
        session: AgentSessionState,
        clean_text: str,
        response_cls: Any,
        route_meta: Optional[Dict[str, Any]] = None,
    ) -> Optional[Any]:
        """Enforce non-overridable financial & credential security gates before routing or state resolution."""
        is_fin, fin_reason = is_financial_transaction_text(clean_text)
        if is_fin:
            record_financial_block(f"agent:{session.session_id}", clean_text)
            cls.transition(session, TurnState.BLOCKED, execution_path=TurnExecutionPath.BLOCKED)
            msg = fin_reason or "Boss, financial transactions are permanently blocked."
            session.add_assistant_message(msg)
            if route_meta is not None:
                route_meta.update({"route_type": "blocked", "model_tier": None, "used_fallback": False})
            return response_cls(text=msg, status=TurnState.BLOCKED.value, execution_status="BLOCKED")

        is_restricted, sec_reason = SecurityInspector.is_query_restricted(clean_text)
        if is_restricted:
            cls.transition(session, TurnState.BLOCKED, execution_path=TurnExecutionPath.BLOCKED)
            msg = sec_reason or "Boss, I cannot access sensitive credentials or bypass system security."
            session.add_assistant_message(msg)
            if route_meta is not None:
                route_meta.update({"route_type": "blocked", "model_tier": None, "used_fallback": False})
            return response_cls(text=msg, status=TurnState.BLOCKED.value, execution_status="BLOCKED")

        return None

    @classmethod
    def handle_preamble_states(
        cls,
        session: AgentSessionState,
        clean_text: str,
        *,
        device_id: Optional[str],
        idempotency_key: Optional[str],
        response_cls: Any,
        route_meta: Optional[Dict[str, Any]] = None,
    ) -> Optional[Any]:
        """
        Resolve active turn states ahead of fresh intent classification:
        1. Security & financial gates
        2. Pending confirmation approval/rejection
        3. Meta-conversational queries
        4. Pending clarification completion/cancellation/redirect
        """
        # 1. Security gates
        blocked = cls.check_security_gates(session, clean_text, response_cls, route_meta=route_meta)
        if blocked is not None:
            return blocked

        # 2. Pending confirmation resolution
        latest_pending = confirmation_manager.get_latest_pending(session_id=session.session_id, device_id=device_id)
        if latest_pending or session.pending_confirmation_id:
            action_id = (latest_pending.id if latest_pending else None) or session.pending_confirmation_id
            if action_id:
                decision = cls.classify_confirmation_reply(clean_text)
                if decision is True:
                    action = confirmation_manager.resolve_action(
                        action_id,
                        confirmed=True,
                        session_id=session.session_id,
                        device_id=device_id,
                    )
                    session.pending_confirmation_id = None
                    if action:
                        logger.info(f"User confirmed action [{action_id}] ({action.tool_name}) in session [{session.session_id}]")
                        return cls.execute_and_observe_tool(
                            session=session,
                            tool_name=action.tool_name,
                            arguments=action.arguments,
                            user_input=clean_text,
                            bypass_confirmation=True,
                            device_id=device_id,
                            confirmation_id=action.id,
                            idempotency_key=f"{idempotency_key}:confirm" if idempotency_key else None,
                            response_cls=response_cls,
                            execution_path=TurnExecutionPath.TURN_GATE,
                        )
                    cls.transition(session, TurnState.READY, execution_path=TurnExecutionPath.TURN_GATE)
                    msg = "Boss, that confirmation request has expired, was already processed, or belongs to another device."
                    session.add_assistant_message(msg)
                    return response_cls(text=msg, status=TurnState.READY.value, execution_status="FAILED")

                if decision is False:
                    rejected = confirmation_manager.resolve_action(
                        action_id,
                        confirmed=False,
                        session_id=session.session_id,
                        device_id=device_id,
                    )
                    session.pending_confirmation_id = None
                    cls.transition(session, TurnState.READY, execution_path=TurnExecutionPath.TURN_GATE)
                    msg = "Cancelled, boss." if rejected else "Boss, there is no active pending confirmation for this device."
                    session.add_assistant_message(msg)
                    return response_cls(
                        text=msg,
                        status=TurnState.READY.value,
                        execution_status="EXECUTED" if rejected else "FAILED",
                    )

        # 3. Conversational Meta Queries
        meta_reply = ContextResolver.resolve_meta_query(clean_text, session, device_id=device_id)
        if meta_reply:
            cls.transition(session, TurnState.DONE, execution_path=TurnExecutionPath.TURN_GATE)
            session.add_assistant_message(meta_reply)
            return response_cls(text=meta_reply, status=TurnState.DONE.value, execution_status="EXECUTED")

        # 4. Pending clarification handling
        if session.pending_clarification:
            lower_input = clean_text.lower()
            if _CLARIFICATION_REDIRECT_RE.match(lower_input):
                session.pending_clarification = None
                return None

            pending = session.pending_clarification
            target_tool, target_args, response_msg, is_resolved = ClarificationEngine.resolve_pending(pending, clean_text)
            if is_resolved and target_tool:
                session.pending_clarification = None
                return cls.execute_and_observe_tool(
                    session=session,
                    tool_name=target_tool,
                    arguments=target_args or {},
                    user_input=clean_text,
                    device_id=device_id,
                    idempotency_key=f"{idempotency_key}:clarify" if idempotency_key else None,
                    response_cls=response_cls,
                    execution_path=TurnExecutionPath.TURN_GATE,
                )

            if ClarificationEngine.is_cancellation(lower_input):
                session.pending_clarification = None
                cls.transition(session, TurnState.READY, execution_path=TurnExecutionPath.TURN_GATE)
                cancel_msg = response_msg or "Understood, boss. Cancelled."
                session.add_assistant_message(cancel_msg)
                return response_cls(text=cancel_msg, status=TurnState.READY.value, execution_status="EXECUTED")

            opts_str = ", ".join(pending.options) if pending.options else ""
            msg = response_msg or (
                f"Boss, please specify: {opts_str}." if opts_str else "Boss, please provide the requested detail."
            )
            cls.transition(session, TurnState.WAITING_CLARIFICATION, execution_path=TurnExecutionPath.TURN_GATE)
            session.add_assistant_message(msg)
            return response_cls(
                text=msg,
                status=TurnState.WAITING_CLARIFICATION.value,
                execution_status="ACCEPTED",
                needs_clarification=True,
                options=pending.options,
            )

        return None

    @classmethod
    def observe_tool_result(
        cls,
        session: AgentSessionState,
        tool_name: str,
        arguments: Dict[str, Any],
        tool_result: ToolResult,
        response_cls: Any,
        *,
        execution_path: Optional[TurnExecutionPath | str] = None,
    ) -> Any:
        """Normalize ToolResult into authoritative AgentSessionState transitions and AgentResponse."""
        if tool_result.needs_clarification:
            cls.transition(session, TurnState.WAITING_CLARIFICATION, execution_path=execution_path)
            target_tool = tool_result.follow_up_tool or tool_name
            session.pending_clarification = PendingClarification(
                tool_name=target_tool,
                arguments=dict(arguments),
                clarification_type=tool_result.clarification_type or "app_choice",
                options=tool_result.options or [],
            )
            session.add_assistant_message(tool_result.message)
            return response_cls(
                text=tool_result.message,
                status=TurnState.WAITING_CLARIFICATION.value,
                execution_status="ACCEPTED",
                tool_called=tool_name,
                tool_result=tool_result.to_dict(),
                needs_clarification=True,
                options=tool_result.options,
            )

        if tool_result.confirmation_required:
            cls.transition(session, TurnState.WAITING_CONFIRMATION, execution_path=execution_path)
            session.pending_confirmation_id = tool_result.confirmation_id
            session.add_assistant_message(tool_result.message)
            return response_cls(
                text=tool_result.message,
                status=TurnState.WAITING_CONFIRMATION.value,
                execution_status="REQUIRES_CONFIRMATION",
                tool_called=tool_name,
                tool_result=tool_result.to_dict(),
                needs_confirmation=True,
                confirmation_id=tool_result.confirmation_id,
            )

        session.record_tool_action(tool_name, arguments, tool_result.to_dict())
        exec_status = (
            tool_result.execution_status.value
            if getattr(tool_result, "execution_status", None)
            else ("EXECUTED" if tool_result.success else "FAILED")
        )

        if not tool_result.success or exec_status in ("FAILED", "UNSUPPORTED", "BLOCKED"):
            resp_status = TurnState.BLOCKED if exec_status == "BLOCKED" else TurnState.ERROR
            cls.transition(session, resp_status, execution_path=execution_path)
            reply_text = tool_result.message or f"Boss, {tool_name} failed ({tool_result.error or exec_status})."
        elif exec_status == "UNKNOWN":
            resp_status = TurnState.UNKNOWN
            cls.transition(session, TurnState.DONE, execution_path=execution_path)
            reply_text = tool_result.message or f"Boss, I attempted {tool_name}, but the outcome could not be verified."
        else:
            resp_status = TurnState.DONE
            cls.transition(session, TurnState.DONE, execution_path=execution_path)
            if tool_result.message:
                reply_text = tool_result.message
            elif exec_status == "STARTED":
                reply_text = f"Started {tool_name}, boss."
            else:
                reply_text = "Done, boss."

        session.add_assistant_message(reply_text)
        return response_cls(
            text=reply_text,
            status=resp_status.value,
            execution_status=exec_status,
            tool_called=tool_name,
            tool_result=tool_result.to_dict(),
        )

    @classmethod
    def execute_and_observe_tool(
        cls,
        *,
        session: AgentSessionState,
        tool_name: str,
        arguments: Dict[str, Any],
        user_input: str,
        response_cls: Any,
        bypass_confirmation: bool = False,
        device_id: Optional[str] = None,
        confirmation_id: Optional[str] = None,
        idempotency_key: Optional[str] = None,
        execution_path: Optional[TurnExecutionPath | str] = None,
    ) -> Any:
        """Execute a tool strictly through central ToolRegistry and apply state transitions."""
        cls.transition(session, TurnState.EXECUTING, execution_path=execution_path)

        lock_refusal = check_lock_screen_restriction(tool_name)
        if lock_refusal:
            cls.transition(session, TurnState.BLOCKED, execution_path=TurnExecutionPath.BLOCKED)
            session.add_assistant_message(lock_refusal)
            return response_cls(text=lock_refusal, status=TurnState.BLOCKED.value, execution_status="BLOCKED")

        tool_result = tool_registry.execute_tool(
            name=tool_name,
            arguments=arguments,
            user_input=user_input,
            bypass_confirmation=bypass_confirmation,
            session_id=session.session_id,
            device_id=device_id,
            idempotency_key=idempotency_key,
            confirmation_id=confirmation_id,
        )
        return cls.observe_tool_result(
            session,
            tool_name,
            arguments,
            tool_result,
            response_cls,
            execution_path=execution_path,
        )

    @classmethod
    def observe_plan_outcome(
        cls,
        *,
        session: AgentSessionState,
        plan: Any,
        success: bool,
        final_msg: str,
        step_results: List[Dict[str, Any]],
        response_cls: Any,
    ) -> Any:
        """Record multi-step plan results cleanly into TurnState, clarification, confirmation, or completion."""
        for step_rec in step_results:
            if step_rec.get("status") in ("completed", "failed"):
                res_dict = step_rec.get("result") or {}
                matching_step = next((s for s in plan.steps if s.step_number == step_rec.get("step")), None)
                session.record_tool_action(
                    step_rec.get("tool", ""),
                    matching_step.arguments if matching_step else {},
                    res_dict,
                )

        clarify_step = next(
            (r for r in step_results if (r.get("result") or {}).get("needs_clarification")),
            None,
        )
        if clarify_step:
            cl_res = clarify_step.get("result") or {}
            matching_step = next((s for s in plan.steps if s.step_number == clarify_step.get("step")), None)
            target_tool = cl_res.get("follow_up_tool") or clarify_step.get("tool") or ""
            session.pending_clarification = PendingClarification(
                tool_name=target_tool,
                arguments=dict(matching_step.arguments) if matching_step else {},
                clarification_type=cl_res.get("clarification_type") or "app_choice",
                options=cl_res.get("options") or [],
            )
            cls.transition(session, TurnState.WAITING_CLARIFICATION, execution_path=TurnExecutionPath.PATH_B_MULTI_STEP)
            c_msg = cl_res.get("message") or final_msg
            session.add_assistant_message(c_msg)
            return response_cls(
                text=c_msg,
                status=TurnState.WAITING_CLARIFICATION.value,
                execution_status="ACCEPTED",
                tool_called=clarify_step.get("tool"),
                tool_result=cl_res,
                needs_clarification=True,
                options=cl_res.get("options"),
            )

        conf_step = next((r for r in step_results if r.get("status") == "requires_confirmation"), None)
        if conf_step:
            c_res = conf_step.get("result") or {}
            cid = c_res.get("confirmation_id")
            cls.transition(session, TurnState.WAITING_CONFIRMATION, execution_path=TurnExecutionPath.PATH_B_MULTI_STEP)
            session.pending_confirmation_id = cid
            c_msg = c_res.get("message") or final_msg
            session.add_assistant_message(c_msg)
            return response_cls(
                text=c_msg,
                status=TurnState.WAITING_CONFIRMATION.value,
                execution_status="REQUIRES_CONFIRMATION",
                tool_called=conf_step.get("tool"),
                tool_result=c_res,
                needs_confirmation=True,
                confirmation_id=cid,
            )

        blocked_step = next((r for r in step_results if r.get("status") == "blocked"), None)
        if blocked_step:
            cls.transition(session, TurnState.BLOCKED, execution_path=TurnExecutionPath.BLOCKED)
            full_response = f"{plan.explanation}\n\nExecution Status:\n{final_msg}"
            session.add_assistant_message(full_response)
            return response_cls(
                text=full_response,
                status=TurnState.BLOCKED.value,
                execution_status="BLOCKED",
                tool_called=blocked_step.get("tool"),
                tool_result={"plan": plan.model_dump(), "results": step_results},
            )

        final_state = TurnState.DONE if success else TurnState.ERROR
        cls.transition(session, final_state, execution_path=TurnExecutionPath.PATH_B_MULTI_STEP)
        full_response = f"{plan.explanation}\n\nExecution Status:\n{final_msg}"
        session.add_assistant_message(full_response)
        return response_cls(
            text=full_response,
            status=final_state.value,
            execution_status="EXECUTED" if success else "FAILED",
            tool_called=plan.steps[0].tool_name if plan.steps else None,
            tool_result={"plan": plan.model_dump(), "results": step_results},
        )

    @classmethod
    def finalize_react_outcome(
        cls,
        *,
        session: AgentSessionState,
        last_tool_name: Optional[str],
        last_tool_result: Optional[ToolResult],
        response_cls: Any,
        synthesized_text: Optional[str] = None,
    ) -> Any:
        """Finalize a ReAct execution loop cleanly with grounded truth-preserving TurnState."""
        last_exec_status = (
            last_tool_result.execution_status.value
            if (last_tool_result and getattr(last_tool_result, "execution_status", None))
            else ("EXECUTED" if (last_tool_result and last_tool_result.success) else "FAILED")
        )
        if not last_tool_result or not last_tool_result.success or last_exec_status in ("FAILED", "UNSUPPORTED", "BLOCKED"):
            resp_status = TurnState.BLOCKED if last_exec_status == "BLOCKED" else TurnState.ERROR
            cls.transition(session, resp_status, execution_path=TurnExecutionPath.PATH_B_LLM)
            final_msg = synthesized_text or (last_tool_result.message if last_tool_result else "Boss, that action failed.")
        elif last_exec_status == "UNKNOWN":
            resp_status = TurnState.UNKNOWN
            cls.transition(session, TurnState.DONE, execution_path=TurnExecutionPath.PATH_B_LLM)
            final_msg = synthesized_text or (last_tool_result.message or "Boss, the outcome could not be verified.")
        else:
            resp_status = TurnState.DONE
            cls.transition(session, TurnState.DONE, execution_path=TurnExecutionPath.PATH_B_LLM)
            final_msg = synthesized_text or (last_tool_result.message or "Done, boss.")
        session.add_assistant_message(final_msg)
        return response_cls(
            text=final_msg,
            status=resp_status.value,
            execution_status=last_exec_status,
            tool_called=last_tool_name,
            tool_result=last_tool_result.to_dict() if last_tool_result else None,
        )
