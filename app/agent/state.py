"""Agent state and multi-turn context tracking."""
from enum import Enum
from typing import List, Dict, Any, Optional
from pydantic import BaseModel, Field
import time


class TurnExecutionPath(str, Enum):
    """Canonical execution paths for DADUS turns."""
    TURN_GATE = "TURN_GATE"
    PATH_A_CONTEXTUAL = "PATH_A_CONTEXTUAL"
    PATH_A_DIRECT = "PATH_A_DIRECT"
    PATH_B_MULTI_STEP = "PATH_B_MULTI_STEP"
    PATH_B_LLM = "PATH_B_LLM"
    PATH_B_OFFLINE_FALLBACK = "PATH_B_OFFLINE_FALLBACK"
    BLOCKED = "BLOCKED"


class TurnState(str, Enum):
    """Canonical session turn lifecycle states (preserving backward-compatible status strings)."""
    READY = "READY"
    LISTENING = "LISTENING"
    UNDERSTANDING = "UNDERSTANDING"
    PLANNING = "PLANNING"
    EXECUTING = "EXECUTING"
    WAITING_CLARIFICATION = "WAITING_CLARIFICATION"
    WAITING_CONFIRMATION = "WAITING_CONFIRMATION"
    PAUSED = "PAUSED"
    RECOVERING = "RECOVERING"
    DONE = "DONE"
    UNKNOWN = "UNKNOWN"
    ERROR = "ERROR"
    BLOCKED = "BLOCKED"
    CANCELLED = "CANCELLED"
    BUSY = "BUSY"


class Message(BaseModel):
    role: str  # "system", "user", "assistant", "tool"
    content: str
    tool_call_id: Optional[str] = None
    tool_name: Optional[str] = None
    timestamp: float = Field(default_factory=time.time)

class PendingClarification(BaseModel):
    tool_name: str
    arguments: Dict[str, Any]
    clarification_type: str  # e.g., "app_choice"
    options: List[str]
    context_data: Dict[str, Any] = Field(default_factory=dict)

class AgentSessionState(BaseModel):
    """Tracks state across conversation turns."""
    session_id: str
    owner_device_id: Optional[str] = None
    status: str = TurnState.READY.value
    execution_path: Optional[str] = None
    messages: List[Message] = Field(default_factory=list)
    pending_clarification: Optional[PendingClarification] = None
    pending_confirmation_id: Optional[str] = None
    active_plan_id: Optional[str] = None
    active_plan_status: Optional[str] = None
    context_entities: Dict[str, Any] = Field(default_factory=dict)
    last_tool_name: Optional[str] = None
    last_tool_args: Optional[Dict[str, Any]] = None
    last_tool_result: Optional[Dict[str, Any]] = None

    def add_user_message(self, text: str) -> None:
        self.messages.append(Message(role="user", content=text))

    def add_assistant_message(self, text: str) -> None:
        self.messages.append(Message(role="assistant", content=text))

    def clear_pending(self) -> None:
        self.pending_clarification = None
        self.pending_confirmation_id = None

    def clear_active_plan(self) -> None:
        self.active_plan_id = None
        self.active_plan_status = None

    def record_tool_action(self, tool_name: str, arguments: Dict[str, Any], result: Optional[Dict[str, Any]] = None) -> None:
        """Dynamically tracks recently manipulated entities for contextual pronoun/anaphora resolution."""
        self.last_tool_name = tool_name
        self.last_tool_args = dict(arguments) if arguments else {}
        self.last_tool_result = dict(result) if result else {}

        # Track active application
        app_cand = arguments.get("app_name") or arguments.get("application")
        if not app_cand and result and isinstance(result.get("data"), dict):
            app_cand = result["data"].get("app_name") or result["data"].get("application") or result["data"].get("name")
        if app_cand and isinstance(app_cand, str):
            self.context_entities["active_app"] = app_cand

        # Track active song/media
        song_cand = arguments.get("song") or (result.get("data", {}).get("song") if result and isinstance(result.get("data"), dict) else None)
        if song_cand and isinstance(song_cand, str):
            self.context_entities["active_song"] = song_cand

        # Track active file/path
        file_cand = arguments.get("path") or arguments.get("file_path")
        if not file_cand and result and isinstance(result.get("data"), dict):
            file_cand = result["data"].get("path") or result["data"].get("latest")
        if file_cand and isinstance(file_cand, str):
            self.context_entities["active_file"] = file_cand

        # Track active software project
        proj_cand = arguments.get("project_name")
        if proj_cand and isinstance(proj_cand, str):
            self.context_entities["active_project"] = proj_cand

        # Track active contact & messaging application
        contact_cand = arguments.get("contact_name")
        if contact_cand and isinstance(contact_cand, str):
            self.context_entities["active_contact"] = contact_cand
        if tool_name == "message_contact":
            msg_app = arguments.get("app_name")
            if not msg_app and result and isinstance(result.get("data"), dict):
                contact_info = result["data"].get("contact")
                if isinstance(contact_info, dict):
                    msg_app = contact_info.get("app_id")
            if msg_app and isinstance(msg_app, str):
                self.context_entities["active_messaging_app"] = msg_app

        if tool_name == "open_app" and result and result.get("success"):
            opened = str(arguments.get("app_name") or "").strip().lower()
            for alias, canonical in (
                ("whatsapp", "whatsapp"),
                ("telegram", "telegram"),
                ("teams", "teams"),
                ("phone link", "phone_link"),
            ):
                if alias in opened:
                    self.context_entities["active_messaging_app"] = canonical
                    break

        if tool_name in ("message_contact", "find_contact") and result and isinstance(result.get("data"), dict):
            resolved_msg_app = result["data"].get("app_id")
            if isinstance(resolved_msg_app, str) and resolved_msg_app.strip():
                self.context_entities["active_messaging_app"] = resolved_msg_app.strip()

        # Track active email thread / full message / active draft for multi-turn revisions
        thread_cand = arguments.get("thread_id")
        if not thread_cand and result and isinstance(result.get("data"), dict):
            latest_t = result["data"].get("latest_thread")
            latest_e = result["data"].get("latest_email")
            if isinstance(latest_t, dict):
                thread_cand = latest_t.get("thread_id")
            elif isinstance(latest_e, dict):
                thread_cand = latest_e.get("thread_id")
            else:
                thread_cand = result["data"].get("thread_id")
        if thread_cand and isinstance(thread_cand, str):
            self.context_entities["active_thread_id"] = thread_cand

        if tool_name in ("read_latest_email", "search_emails", "find_recruiter_emails") and result and isinstance(result.get("data"), dict):
            latest_e = result["data"].get("latest_email") or result["data"]
            if isinstance(latest_e, dict) and latest_e.get("subject"):
                self.context_entities["active_email"] = {
                    "sender": latest_e.get("sender") or latest_e.get("recruiter_name", ""),
                    "recipient": latest_e.get("recipient", ""),
                    "cc": latest_e.get("cc", ""),
                    "subject": latest_e.get("subject", ""),
                    "date": latest_e.get("date", ""),
                    "thread_id": latest_e.get("thread_id", ""),
                    "body_excerpt": (latest_e.get("body_text") or latest_e.get("snippet") or "")[:1000],
                }

        if tool_name == "draft_email" and result and isinstance(result.get("data"), dict):
            d = result["data"]
            self.context_entities["active_email_draft"] = {
                "draft_id": d.get("draft_id"),
                "to": arguments.get("to") or d.get("to", ""),
                "cc": arguments.get("cc") or d.get("cc", ""),
                "bcc": arguments.get("bcc") or d.get("bcc", ""),
                "subject": arguments.get("subject") or d.get("subject", ""),
                "body": arguments.get("body") or d.get("body", ""),
                "thread_id": arguments.get("thread_id") or d.get("thread_id", ""),
            }

        # Track active search query / structured results and active reminder
        if tool_name in ("search_web", "search_youtube"):
            q = arguments.get("query")
            if q and isinstance(q, str):
                self.context_entities["active_search_query"] = q
            if result and isinstance(result.get("data"), dict) and isinstance(result["data"].get("results"), list):
                self.context_entities["active_search_results"] = result["data"]["results"]

        if tool_name in ("create_reminder", "modify_reminder"):
            rem_title = arguments.get("title") or (result.get("data", {}).get("title") if result and isinstance(result.get("data"), dict) else None)
            if rem_title and isinstance(rem_title, str):
                self.context_entities["active_reminder_title"] = rem_title
