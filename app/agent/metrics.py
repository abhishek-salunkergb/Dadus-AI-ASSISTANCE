"""Privacy-safe observable routing, latency, fallback, and outcome metrics for DADUS.

Records only operational telemetry (route type, model tier, tool name, execution status,
and elapsed milliseconds). Never records user message text, email content, secrets, or arguments.
"""
import threading
import time
from collections import deque
from typing import Any, Deque, Dict, Optional


class RoutingMetricsTracker:
    """Thread-safe metrics aggregator for hybrid deterministic + LLM execution."""

    def __init__(self, history_limit: int = 50):
        self._lock = threading.RLock()
        self._history: Deque[Dict[str, Any]] = deque(maxlen=history_limit)
        self.reset()

    def reset(self) -> None:
        with self._lock:
            self.total_requests: int = 0
            self.deterministic_count: int = 0
            self.llm_count: int = 0
            self.llm_fallback_count: int = 0
            self.clarification_count: int = 0
            self.blocked_count: int = 0
            self.det_latency_ms_sum: float = 0.0
            self.llm_latency_ms_sum: float = 0.0
            self.model_tier_counts: Dict[str, int] = {"fast": 0, "standard": 0, "complex": 0}
            self.outcomes_by_status: Dict[str, int] = {}
            self.executive_runs: int = 0
            self.paused_steps: int = 0
            self.failed_steps: int = 0
            self.recovery_attempts: int = 0
            self.resume_count: int = 0
            self.checkpoint_failures: int = 0
            self.executive_llm_calls: int = 0
            self._history.clear()

    def record(
        self,
        *,
        route_type: str,  # "deterministic" | "llm" | "llm_fallback" | "clarification" | "blocked"
        execution_status: str,
        latency_ms: float,
        tool_name: Optional[str] = None,
        model_tier: Optional[str] = None,
        used_fallback: bool = False,
    ) -> None:
        safe_status = str(execution_status or "UNKNOWN").upper()
        safe_tool = str(tool_name)[:64] if tool_name else None
        lat = max(0.0, round(float(latency_ms), 2))
        with self._lock:
            self.total_requests += 1
            if route_type == "deterministic":
                self.deterministic_count += 1
                self.det_latency_ms_sum += lat
            elif route_type == "llm":
                self.llm_count += 1
                self.llm_latency_ms_sum += lat
            elif route_type == "llm_fallback":
                self.llm_fallback_count += 1
                self.deterministic_count += 1
                self.det_latency_ms_sum += lat
            elif route_type == "clarification":
                self.clarification_count += 1
            elif route_type == "blocked":
                self.blocked_count += 1

            if used_fallback and route_type != "llm_fallback":
                self.llm_fallback_count += 1

            if model_tier in self.model_tier_counts:
                self.model_tier_counts[model_tier] += 1

            self.outcomes_by_status[safe_status] = self.outcomes_by_status.get(safe_status, 0) + 1
            self._history.append({
                "timestamp": round(time.time(), 3),
                "route_type": route_type,
                "model_tier": model_tier,
                "tool_name": safe_tool,
                "execution_status": safe_status,
                "latency_ms": lat,
            })

    def record_executive_event(
        self,
        *,
        run_started: bool = False,
        paused_step: bool = False,
        failed_step: bool = False,
        recovery_attempt: bool = False,
        resumed: bool = False,
        checkpoint_failure: bool = False,
        llm_calls: int = 0,
    ) -> None:
        with self._lock:
            if run_started:
                self.executive_runs += 1
            if paused_step:
                self.paused_steps += 1
            if failed_step:
                self.failed_steps += 1
            if recovery_attempt:
                self.recovery_attempts += 1
            if resumed:
                self.resume_count += 1
            if checkpoint_failure:
                self.checkpoint_failures += 1
            if llm_calls > 0:
                self.executive_llm_calls += int(llm_calls)

    def snapshot(self) -> Dict[str, Any]:
        with self._lock:
            avg_det = round(self.det_latency_ms_sum / self.deterministic_count, 2) if self.deterministic_count else 0.0
            avg_llm = round(self.llm_latency_ms_sum / self.llm_count, 2) if self.llm_count else 0.0
            return {
                "total_requests": self.total_requests,
                "deterministic_count": self.deterministic_count,
                "llm_count": self.llm_count,
                "llm_fallback_count": self.llm_fallback_count,
                "clarification_count": self.clarification_count,
                "blocked_count": self.blocked_count,
                "avg_deterministic_ms": avg_det,
                "avg_llm_ms": avg_llm,
                "model_tier_counts": dict(self.model_tier_counts),
                "outcomes_by_status": dict(self.outcomes_by_status),
                "executive_metrics": {
                    "executive_runs": self.executive_runs,
                    "paused_steps": self.paused_steps,
                    "failed_steps": self.failed_steps,
                    "recovery_attempts": self.recovery_attempts,
                    "resume_count": self.resume_count,
                    "checkpoint_failures": self.checkpoint_failures,
                    "executive_llm_calls": self.executive_llm_calls,
                },
                "recent_events": list(self._history),
            }


routing_metrics = RoutingMetricsTracker()
