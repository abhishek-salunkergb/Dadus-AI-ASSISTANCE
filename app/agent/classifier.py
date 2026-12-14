"""PathAClassifier: single authoritative boundary between deterministic Path A and cognitive Path B."""
from dataclasses import dataclass, field
import logging
import re
from typing import Any, Dict, List, Optional

from app.agent.context import ContextResolver
from app.agent.planner import ExecutionPlan, task_planner
from app.agent.router import PlannedToolCall, intent_router
from app.agent.state import AgentSessionState, TurnExecutionPath

logger = logging.getLogger("DADUS.PathAClassifier")


@dataclass
class PathDecision:
    """Structured routing decision emitted by PathAClassifier."""
    path: TurnExecutionPath
    reason: str
    planned_call: Optional[PlannedToolCall] = None
    direct_reply: Optional[str] = None
    plan: Optional[ExecutionPlan] = None
    complexity: str = "fast"
    route_type: str = "deterministic"  # deterministic | llm | llm_fallback | blocked
    model_tier: Optional[str] = None
    used_fallback: bool = False
    meta: Dict[str, Any] = field(default_factory=dict)


class PathAClassifier:
    """
    Establishes one coherent decision order across ContextResolver, IntentRouter, and TaskPlanner:
    1. Path A Contextual (anaphora/repetition bound to active session entities)
    2. Path A Direct (validated deterministic atomic/compound shortcuts -> 0 LLM calls)
    3. Path B Multi-Step (TaskPlanner for genuine compound goals not handled atomically)
    4. Path B Cognitive (LLM + ToolSelector + ReAct) or deterministic offline fallback
    """

    @classmethod
    def classify(
        cls,
        clean_text: str,
        session: AgentSessionState,
        *,
        conversation_history: List[Dict[str, str]],
        session_context: Optional[Dict[str, Any]] = None,
        device_id: Optional[str] = None,
        route_meta: Optional[Dict[str, Any]] = None,
    ) -> PathDecision:
        # 1. Contextual anaphora & repetition (must run before generic regex or planning)
        ctx_tool, ctx_args, ctx_direct = ContextResolver.resolve_contextual_reference(clean_text, session)
        if ctx_direct is not None:
            decision = PathDecision(
                path=TurnExecutionPath.PATH_A_CONTEXTUAL,
                reason="contextual_direct_reply",
                direct_reply=ctx_direct,
                route_type="deterministic",
            )
            cls._sync_meta(route_meta, decision)
            return decision
        if ctx_tool:
            decision = PathDecision(
                path=TurnExecutionPath.PATH_A_CONTEXTUAL,
                reason=f"contextual_tool:{ctx_tool}",
                planned_call=PlannedToolCall(tool_name=ctx_tool, arguments=ctx_args or {}, confidence=1.0),
                route_type="deterministic",
            )
            cls._sync_meta(route_meta, decision)
            return decision

        # 2. Deterministic Fast-Path A (explicit compound shortcuts & atomic commands beat TaskPlanner splitting)
        has_explicit_seq = bool(re.search(r"\b(?:and\s+then|and\s+also|after\s+that)\b", clean_text, re.IGNORECASE))
        fast_call, fast_reply = (None, None) if has_explicit_seq else intent_router.route_fast_path(clean_text)
        if fast_call or fast_reply:
            if fast_call:
                fast_call.confidence = 1.0
            decision = PathDecision(
                path=TurnExecutionPath.PATH_A_DIRECT,
                reason=f"fast_path:{fast_call.tool_name if fast_call else 'direct_reply'}",
                planned_call=fast_call,
                direct_reply=fast_reply,
                route_type="deterministic",
            )
            cls._sync_meta(route_meta, decision)
            return decision

        # 3. Genuine Multi-Step Path B Planning (evaluated only after Path A found no atomic/compound shortcut)
        if task_planner.is_multi_step_request(clean_text):
            plan = task_planner.create_plan(
                clean_text,
                device_id=device_id,
                session_context=session_context,
            )
            if plan is not None:
                decision = PathDecision(
                    path=TurnExecutionPath.PATH_B_MULTI_STEP,
                    reason=f"multi_step_plan:{len(plan.steps)}",
                    plan=plan,
                    complexity="complex",
                    route_type="llm" if (plan.steps and len(plan.steps) >= 2) else "deterministic",
                )
                cls._sync_meta(route_meta, decision)
                return decision

        # 4. Path B Cognitive (LLM + ToolSelector) with honest deterministic offline/error fallback
        planned_call, direct_reply, cog_meta = intent_router.route_cognitive_or_fallback(
            clean_text,
            conversation_history,
            session_context=session_context,
            device_id=device_id,
        )
        route_type = cog_meta.get("route_type", "deterministic")
        model_tier = cog_meta.get("model_tier")
        used_fallback = bool(cog_meta.get("used_fallback", False))
        path = (
            TurnExecutionPath.BLOCKED
            if route_type == "blocked"
            else (
                TurnExecutionPath.PATH_B_LLM
                if (planned_call and planned_call.routed_by_llm) or (route_type == "llm")
                else TurnExecutionPath.PATH_B_OFFLINE_FALLBACK
            )
        )
        decision = PathDecision(
            path=path,
            reason=str(cog_meta.get("reason") or route_type),
            planned_call=planned_call,
            direct_reply=direct_reply,
            complexity=cog_meta.get("complexity", "fast"),
            route_type=route_type,
            model_tier=model_tier,
            used_fallback=used_fallback,
        )
        cls._sync_meta(route_meta, decision)
        return decision

    @staticmethod
    def _sync_meta(route_meta: Optional[Dict[str, Any]], decision: PathDecision) -> None:
        if route_meta is not None:
            route_meta.update({
                "route_type": decision.route_type,
                "model_tier": decision.model_tier,
                "used_fallback": decision.used_fallback,
                "execution_path": decision.path.value,
            })
