"""Intelligent multi-step tool planner for DADUS agent.
Decomposes compound goals into validated tool execution pipelines.
"""
from concurrent.futures import ThreadPoolExecutor
from typing import List, Dict, Any, Optional, Tuple
import re
import json
import logging
from pydantic import BaseModel, Field

from app.tools.registry import tool_registry
from app.tools.base import ToolResult
from app.agent.llm_provider import llm_manager

logger = logging.getLogger("DADUS.Planner")

class PlanStep(BaseModel):
    step_number: int
    tool_name: str
    arguments: Dict[str, Any]
    description: str
    depends_on: List[int] = Field(default_factory=list)
    parallel_group: Optional[str] = None

class ExecutionPlan(BaseModel):
    goal: str
    explanation: str
    steps: List[PlanStep]

def _resolve_template_val(val: Any, context: Dict[str, Any]) -> Any:
    """Recursively resolves dynamic references like {{step_1.path}}, {{step_1.data.key}}, {{last_step.file_path}}."""
    if isinstance(val, str):
        matches = re.findall(r"\{\{([^}]+)\}\}", val)
        if not matches:
            return val
        if len(matches) == 1 and val.strip() == f"{{{{{matches[0]}}}}}":
            expr = matches[0].strip()
            resolved = _lookup_in_context(expr, context)
            return resolved if resolved is not None else val
        res_str = val
        for expr in matches:
            resolved = _lookup_in_context(expr.strip(), context)
            res_str = res_str.replace(f"{{{{{expr}}}}}", str(resolved if resolved is not None else ""))
        return res_str
    elif isinstance(val, dict):
        return {k: _resolve_template_val(v, context) for k, v in val.items()}
    elif isinstance(val, list):
        return [_resolve_template_val(v, context) for v in val]
    return val

def _lookup_in_context(expr: str, context: Dict[str, Any]) -> Any:
    parts = expr.split(".")
    curr = context
    for part in parts:
        if isinstance(curr, dict) and part in curr:
            curr = curr[part]
        elif hasattr(curr, part):
            curr = getattr(curr, part)
        else:
            return None
    return curr

def _extract_project_target(text: str) -> Optional[str]:
    """Dynamically extracts a target project name from compound natural language phrasing."""
    match = re.search(r"(?:find|open|locate)\s+(?:my\s+)?([a-zA-Z0-9_\-]+?)(?:\s+project)?(?:\s+and|\s+in|\sto|,|$)", text, re.IGNORECASE)
    if match:
        cand = match.group(1).strip()
        if cand.lower() not in ["my", "the", "a", "this", "our", ""]:
            return cand
    return None

def _extract_editor_target(text: str) -> str:
    """Extracts target code editor or queries user's preferred editor from persistent memory."""
    from app.memory.memory import memory_store
    lower = text.lower()
    if "cursor" in lower:
        return "Cursor"
    if "notepad" in lower:
        return "Notepad"
    if "pycharm" in lower:
        return "PyCharm"
    if any(w in lower for w in ["vs code", "vscode", "code"]):
        return "Visual Studio Code"
    return memory_store.get_preferred_code_editor() or "Visual Studio Code"


class TaskPlanner:
    """Plans and coordinates multi-step agent workflows."""

    @classmethod
    def is_multi_step_request(cls, text: str) -> bool:
        """Detect if user query requires a sequence of multiple tool actions (conjunctions or comma-separated verb chains)."""
        lower = text.lower()
        if any(p in lower for p in ["explain what you are doing", "explain before executing", "explain your plan"]):
            return True
        if re.search(r"\b(?:and\s+then|then|and\s+also|after\s+that)\b", lower):
            return True

        action_verbs = (
            r"^(?:please\s+|can\s+you\s+)?(?:open|launch|start|close|quit|play|pause|set|create|add|find|"
            r"search|check|read|summarize|extract|write|save|send|email|whatsapp|telegram|message|delete|"
            r"take|wrap|resume|mute|unmute|lock|turn|remember|list|show|inspect|tell)\b"
        )
        # Split across both conjunctions and comma/semicolon action chains
        clauses = [c.strip() for c in re.split(r"(?:\b(?:and|then)\b|[,;])", lower) if c.strip()]
        if len(clauses) >= 2:
            action_clauses = sum(1 for c in clauses if re.search(action_verbs, c))
            if action_clauses >= 2:
                return True
        return False

    @classmethod
    def create_plan(
        cls,
        text: str,
        device_id: Optional[str] = None,
        session_context: Optional[Dict[str, Any]] = None,
    ) -> Optional[ExecutionPlan]:
        """Decompose request into a structured multi-step execution plan."""
        from app.security.financial_guard import is_financial_transaction_text, record_financial_block
        is_fin, _ = is_financial_transaction_text(text)
        if is_fin:
            record_financial_block("task_planner:create_plan", text)
            return None

        lower = text.lower()
        proj = _extract_project_target(text)
        editor = _extract_editor_target(text)

        # 1. Meta-explanation request: User asks how multi-step workflows are evaluated
        if any(p in lower for p in ["explain what you are doing before executing", "explain before executing", "explain your plan"]):
            steps: List[PlanStep] = []
            if proj:
                steps.append(PlanStep(
                    step_number=1,
                    tool_name="find_project_and_open",
                    arguments={"project_name": proj, "editor": editor},
                    description=f"Locate '{proj}' project and open in {editor}"
                ))
                if "github" in lower:
                    steps.append(PlanStep(
                        step_number=2,
                        tool_name="open_project_github",
                        arguments={"project_name": proj},
                        description=f"Open GitHub repository for '{proj}' in browser"
                    ))

            explanation = (
                "Boss, before executing any multi-step task, here is my controlled procedure:\n"
                "1. Understand Intent: Break down your compound request into sequential steps.\n"
                "2. Resource Discovery: Locate project folders, git configurations, and target tools.\n"
                "3. Safety Check: Verify tool permissions and ensure non-destructive execution.\n"
                "4. Step-by-Step Execution: Run each tool in order, verifying success at every stage.\n"
                "5. Final Status: Report the outcome of all completed operations."
            )
            return ExecutionPlan(goal=text, explanation=explanation, steps=steps)

        # 2. Multi-step workflow: Locate project folder, open in editor, and launch git origin in browser
        if "github" in lower and any(w in lower for w in ["open in", "open it in", "code", "editor", "vscode", "vs code", "cursor", "pycharm"]):
            target_proj = proj or "current project"
            steps = [
                PlanStep(
                    step_number=1,
                    tool_name="find_project_and_open",
                    arguments={"project_name": target_proj, "editor": editor},
                    description=f"Locate '{target_proj}' project and open it in {editor}"
                ),
                PlanStep(
                    step_number=2,
                    tool_name="open_project_github",
                    arguments={"project_name": target_proj},
                    description=f"Find git origin configuration and open GitHub repository for '{target_proj}'"
                )
            ]
            explanation = (
                f"Boss, here is my plan:\n"
                f"1. Search your computer to find the '{target_proj}' project folder and launch it in {editor}.\n"
                f"2. Inspect the project's repository configuration and open its GitHub page in your browser."
            )
            return ExecutionPlan(goal=text, explanation=explanation, steps=steps)

        # 3. Single compound action: Project search + editor launch
        if any(w in lower for w in ["find my", "open my"]) and any(w in lower for w in ["in vs code", "in code editor", "in editor", "in cursor", "in pycharm"]):
            target_proj = proj or "project"
            steps = [
                PlanStep(
                    step_number=1,
                    tool_name="find_project_and_open",
                    arguments={"project_name": target_proj, "editor": editor},
                    description=f"Locate '{target_proj}' and launch it in {editor}"
                )
            ]
            explanation = f"Boss, I will locate your '{target_proj}' directory and open it directly in {editor}."
            return ExecutionPlan(goal=text, explanation=explanation, steps=steps)

        # 4. Adaptive synthesis guard: when a workflow must read/inspect live content and summarize/compose
        # before creating/sending a derived output, hand off to adaptive CognitiveExecutive/ReAct so the LLM
        # sees the real extracted text before synthesizing content.
        requires_content_synthesis = (
            any(w in lower for w in ("summarize", "summary", "important points", "key points", "analyze", "what do they want"))
            and any(w in lower for w in ("read", "report", "document", "file", "pdf", "docx", "email"))
        )

        # 5. LLM-Backed Multi-Step DAG Decomposition (when an LLM backend is active and static DAG applies)
        if llm_manager.resolve_active_backend() is not None and not requires_content_synthesis:
            llm_plan = cls._create_plan_with_llm(text, device_id=device_id, session_context=session_context)
            if llm_plan:
                return llm_plan

        if llm_manager.resolve_active_backend() is not None and requires_content_synthesis:
            return None

        # 5. Generalized Sequential Intent Pipeline (offline deterministic fallback)
        clauses = [c.strip() for c in re.split(r"\b(?:and\s+then|then|and\s+also|after\s+that|and)\b", text, flags=re.IGNORECASE) if c.strip()]
        if len(clauses) > 1:
            from app.agent.router import intent_router
            discovered_steps: List[PlanStep] = []
            for clause in clauses:
                sub_query = re.sub(r"^(?:please\s+|can\s+you\s+|dadus\s+|also\s+)", "", clause, flags=re.IGNORECASE).strip()
                if not sub_query:
                    continue
                planned, _ = intent_router.route_intent(
                    sub_query,
                    [],
                    session_context=session_context,
                    device_id=device_id,
                )
                if planned and planned.tool_name:
                    step_num = len(discovered_steps) + 1
                    discovered_steps.append(PlanStep(
                        step_number=step_num,
                        tool_name=planned.tool_name,
                        arguments=planned.arguments,
                        description=f"{planned.tool_name.replace('_', ' ').title()} ({sub_query})"
                    ))

            if len(discovered_steps) >= 2:
                explanation = "Boss, executing your sequence of actions:\n" + "\n".join(
                    f"{s.step_number}. {s.description}" for s in discovered_steps
                )
                return ExecutionPlan(goal=text, explanation=explanation, steps=discovered_steps)

        return None

    @classmethod
    def _create_plan_with_llm(
        cls,
        text: str,
        device_id: Optional[str] = None,
        session_context: Optional[Dict[str, Any]] = None,
    ) -> Optional[ExecutionPlan]:
        """Uses the active LLM backend to decompose arbitrary compound goals into a validated DAG plan."""
        try:
            selected_tools = tool_registry.select_tools(
                query=text,
                session_context=session_context,
                device_id=device_id,
                complexity="complex",
                max_tools=24,
            ) or tool_registry.list_tools()
            catalog_lines = []
            for t in selected_tools:
                schema = t.args_schema.model_json_schema()
                props = list(schema.get("properties", {}).keys())
                catalog_lines.append(f"- {t.name}({', '.join(props)}): {t.description}")

            system_prompt = (
                "You are DADUS's Multi-Step Task Planner. Decompose the user's compound goal into a structured JSON execution plan.\n"
                "You may reference outputs from earlier steps using {{step_1.data.path}} or {{last_step.data.file_path}}.\n"
                "For independent read-only steps that can run concurrently, set the same 'parallel_group' string and leave 'depends_on' empty.\n"
                "Available tools:\n" + "\n".join(catalog_lines) + "\n\n"
                "Respond ONLY with valid JSON matching:\n"
                '{"explanation": "Boss, here is my plan: ...", "steps": [{"step_number": 1, "tool_name": "...", "arguments": {...}, "description": "...", "depends_on": [], "parallel_group": null}]}'
            )

            resp = llm_manager.chat_completion(
                messages=[
                    {"role": "system", "content": system_prompt},
                    {"role": "user", "content": text}
                ],
                tools=None
            )
            raw = (resp.choices[0].message.content or "").strip()
            # Strip optional markdown code fences
            raw = re.sub(r"^```(?:json)?\s*", "", raw)
            raw = re.sub(r"\s*```$", "", raw).strip()

            data = json.loads(raw)
            raw_steps = data.get("steps", [])
            valid_steps: List[PlanStep] = []
            for idx, s in enumerate(raw_steps, 1):
                tname = s.get("tool_name")
                if not tname or not tool_registry.get_tool(tname):
                    logger.warning(f"LLM planner proposed unknown tool '{tname}', rejecting plan.")
                    return None
                valid_steps.append(PlanStep(
                    step_number=idx,
                    tool_name=tname,
                    arguments=s.get("arguments") or {},
                    description=s.get("description") or tname.replace("_", " ").title(),
                    depends_on=[int(d) for d in (s.get("depends_on") or []) if isinstance(d, (int, str)) and str(d).isdigit()],
                    parallel_group=str(s["parallel_group"]) if s.get("parallel_group") else None,
                ))

            if len(valid_steps) >= 2:
                explanation = data.get("explanation") or "Boss, executing your multi-step plan:"
                return ExecutionPlan(goal=text, explanation=explanation, steps=valid_steps)
        except Exception as ex:
            logger.warning(f"LLM planning failed, falling back to deterministic planner: {ex}")
        return None

    @classmethod
    def execute_plan(
        cls,
        plan: ExecutionPlan,
        user_input: str,
        session_id: str = "default_session",
        device_id: Optional[str] = None,
        idempotency_key: Optional[str] = None,
    ) -> Tuple[bool, str, List[Dict[str, Any]]]:
        """Execute each step in the plan sequentially with DAG data-piping and verification."""
        from app.agent.cognitive_executive import StepSideEffectClass, TOOL_SIDE_EFFECT_MAP
        from app.security.lock_screen import check_lock_screen_restriction
        from app.security.financial_guard import inspect_tool_call_financial_policy, record_financial_block

        results = []
        messages = []
        all_success = True
        pipeline_context: Dict[str, Any] = {}
        idx = 0

        def _prepare_args(step_obj: PlanStep) -> Dict[str, Any]:
            resolved_args = _resolve_template_val(dict(step_obj.arguments), pipeline_context)
            if "last_step" in pipeline_context and isinstance(pipeline_context["last_step"], dict):
                last_data = pipeline_context["last_step"].get("data")
                if isinstance(last_data, dict):
                    piped_path = last_data.get("file_path") or last_data.get("path") or last_data.get("screenshot_path")
                    if piped_path:
                        if "path" in resolved_args and (not resolved_args["path"] or resolved_args["path"] == "file"):
                            resolved_args["path"] = piped_path
                        elif "file_path" in resolved_args and not resolved_args["file_path"]:
                            resolved_args["file_path"] = piped_path
                    piped_contact = last_data.get("contact")
                    if isinstance(piped_contact, dict):
                        piped_email = piped_contact.get("email")
                        if piped_email and "recipient" in resolved_args and not resolved_args["recipient"]:
                            resolved_args["recipient"] = piped_email
            return resolved_args

        while idx < len(plan.steps):
            step = plan.steps[idx]

            # Safe parallel fan-out for adjacent read-only steps sharing a parallel_group
            batch = [step]
            if step.parallel_group and TOOL_SIDE_EFFECT_MAP.get(step.tool_name, StepSideEffectClass.NON_IDEMPOTENT_EXTERNAL) == StepSideEffectClass.READ_ONLY:
                j = idx + 1
                while j < len(plan.steps):
                    nxt = plan.steps[j]
                    if (
                        nxt.parallel_group == step.parallel_group
                        and TOOL_SIDE_EFFECT_MAP.get(nxt.tool_name, StepSideEffectClass.NON_IDEMPOTENT_EXTERNAL) == StepSideEffectClass.READ_ONLY
                        and not any(d in [b.step_number for b in batch] for d in nxt.depends_on)
                    ):
                        batch.append(nxt)
                        j += 1
                    else:
                        break

            if len(batch) > 1:
                batch_prepped: List[Tuple[PlanStep, Dict[str, Any]]] = []
                blocked_stop = False
                for bstep in batch:
                    lock_ref = check_lock_screen_restriction(bstep.tool_name)
                    if lock_ref:
                        all_success = False
                        messages.append(lock_ref)
                        results.append({"step": bstep.step_number, "tool": bstep.tool_name, "error": "lock_screen_restriction"})
                        blocked_stop = True
                        break
                    rargs = _prepare_args(bstep)
                    is_fin, fin_reason = inspect_tool_call_financial_policy(bstep.tool_name, rargs, user_input)
                    if is_fin:
                        record_financial_block(f"task_planner:step_{bstep.step_number}", f"{bstep.tool_name} {rargs}")
                        all_success = False
                        messages.append(fin_reason or "Blocked financial transaction step.")
                        results.append({"step": bstep.step_number, "tool": bstep.tool_name, "error": "FINANCIAL_ACTION_PROHIBITED", "status": "blocked"})
                        blocked_stop = True
                        break
                    batch_prepped.append((bstep, rargs))
                if blocked_stop:
                    for rem in plan.steps[idx + len(results):]:
                        results.append({"step": rem.step_number, "tool": rem.tool_name, "status": "skipped"})
                    break

                def _exec_parallel(pair: Tuple[PlanStep, Dict[str, Any]]):
                    bs, bargs = pair
                    sid_key = f"{idempotency_key}:step_{bs.step_number}" if idempotency_key else None
                    return bs, tool_registry.execute_tool(
                        name=bs.tool_name,
                        arguments=bargs,
                        user_input=user_input,
                        session_id=session_id,
                        device_id=device_id,
                        idempotency_key=sid_key,
                    )

                with ThreadPoolExecutor(max_workers=min(4, len(batch_prepped))) as pool:
                    batch_outcomes = list(pool.map(_exec_parallel, batch_prepped))

                failed_in_batch = False
                for bs, res in batch_outcomes:
                    step_record = {"step": bs.step_number, "tool": bs.tool_name, "result": res.to_dict()}
                    results.append(step_record)
                    pipeline_context[f"step_{bs.step_number}"] = res.to_dict()
                    pipeline_context["last_step"] = res.to_dict()
                    if not res.success:
                        all_success = False
                        step_record["status"] = "failed"
                        messages.append(f"Step {bs.step_number} encountered an issue: {res.message}")
                        failed_in_batch = True
                    else:
                        step_record["status"] = "completed"
                        messages.append(res.message)
                idx += len(batch)
                if failed_in_batch:
                    for rem in plan.steps[idx:]:
                        results.append({"step": rem.step_number, "tool": rem.tool_name, "status": "skipped"})
                    break
                continue

            lock_refusal = check_lock_screen_restriction(step.tool_name)
            if lock_refusal:
                all_success = False
                messages.append(lock_refusal)
                results.append({"step": step.step_number, "tool": step.tool_name, "error": "lock_screen_restriction"})
                break

            # 1. Resolve dynamic argument references (e.g. {{step_1.data.path}} or {{last_step.data.file_path}})
            resolved_args = _prepare_args(step)

            # 1b. Financial policy check on resolved step before tool execution
            is_fin_step, fin_step_reason = inspect_tool_call_financial_policy(step.tool_name, resolved_args, user_input)
            if is_fin_step:
                record_financial_block(f"task_planner:step_{step.step_number}", f"{step.tool_name} {resolved_args}")
                all_success = False
                messages.append(fin_step_reason or "Blocked financial transaction step.")
                results.append({"step": step.step_number, "tool": step.tool_name, "error": "FINANCIAL_ACTION_PROHIBITED", "status": "blocked"})
                for remaining in plan.steps[idx + 1:]:
                    results.append({"step": remaining.step_number, "tool": remaining.tool_name, "status": "skipped"})
                break

            logger.info(f"Executing Plan Step {step.step_number}: {step.tool_name} with resolved args={resolved_args}")
            step_idem = f"{idempotency_key}:step_{step.step_number}" if idempotency_key else None
            res = tool_registry.execute_tool(
                name=step.tool_name,
                arguments=resolved_args,
                user_input=user_input,
                session_id=session_id,
                device_id=device_id,
                idempotency_key=step_idem,
            )
            step_record = {"step": step.step_number, "tool": step.tool_name, "result": res.to_dict()}
            results.append(step_record)

            # Store in pipeline execution context for dependent future steps
            step_key = f"step_{step.step_number}"
            pipeline_context[step_key] = res.to_dict()
            pipeline_context["last_step"] = res.to_dict()

            if res.confirmation_required:
                all_success = False
                step_record["status"] = "requires_confirmation"
                messages.append(f"Step {step.step_number} requires confirmation: {res.message}")
                for remaining in plan.steps[idx + 1:]:
                    results.append({"step": remaining.step_number, "tool": remaining.tool_name, "status": "skipped"})
                break

            if not res.success:
                all_success = False
                step_record["status"] = "failed"
                messages.append(f"Step {step.step_number} encountered an issue: {res.message}")
                for remaining in plan.steps[idx + 1:]:
                    results.append({"step": remaining.step_number, "tool": remaining.tool_name, "status": "skipped"})
                break
            else:
                step_record["status"] = "completed"
                messages.append(res.message)
            idx += 1

        final_msg = " ".join(messages)
        return all_success, final_msg, results

task_planner = TaskPlanner()
