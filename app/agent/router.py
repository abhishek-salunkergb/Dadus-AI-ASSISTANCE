"""Intent classification and structured tool determination for DADUS.
Supports both OpenAI-compatible tool calling and an offline deterministic parser.
"""
import re
import json
import logging
from typing import Optional, Dict, Any, List, Tuple
from app.config.settings import settings
from app.tools.registry import tool_registry
from app.security.permissions import SecurityInspector
from app.agent.prompts import get_system_prompt
from app.agent.llm_provider import llm_manager

logger = logging.getLogger("DADUS.Router")

WAKE_PREFIXES = ["hey dadus", "dadus", "ok dadus", "hi dadus"]

_EXACT_GREETINGS: Dict[str, str] = {
    "": "Hello, boss. DADUS is ready. How can I help?",
    "hi": "Hello, boss. DADUS is ready. How can I help?",
    "hello": "Hello, boss. DADUS is ready. How can I help?",
    "hey": "Hello, boss. DADUS is ready. How can I help?",
    "hey there": "Hello, boss. DADUS is ready. How can I help?",
    "yo": "Hello, boss. DADUS is ready. How can I help?",
    "good morning": "Good morning, boss. Ready when you are.",
    "morning": "Good morning, boss. Ready when you are.",
    "good afternoon": "Good afternoon, boss. How can I help?",
    "afternoon": "Good afternoon, boss. How can I help?",
    "good evening": "Good evening, boss. How can I assist?",
    "evening": "Good evening, boss. How can I assist?",
    "how are you": "All systems operational, boss. What would you like me to handle?",
    "how are you doing": "All systems operational, boss. What would you like me to handle?",
    "status report": "All systems operational, boss. What would you like me to handle?",
    "thanks": "You're welcome, boss.",
    "thank you": "You're welcome, boss.",
    "thank you dadus": "You're welcome, boss.",
    "thanks dadus": "You're welcome, boss.",
    "great job": "You're welcome, boss.",
    "awesome": "You're welcome, boss.",
}

_FAST_PHRASE_TOOLS: Tuple[Tuple[Tuple[str, ...], str, Dict[str, Any], Tuple[str, ...]], ...] = (
    (("record a video", "record video", "take a video", "start recording video"), "record_video", {}, ()),
    (("show my recent photos", "show recent photos", "recent photos", "my recent photos", "show my photos", "show recent pictures"), "show_recent_photos", {"limit": 5}, ()),
    (("open my gallery", "open gallery", "open photos", "open my photos", "my gallery", "open picture library", "open my pictures"), "open_gallery", {}, ("close",)),
    (("read my latest email", "read latest email", "check my latest email", "check my email", "what is my latest email", "latest email"), "read_latest_email", {}, ("send", "reply", "respond", "draft", "compose", "delete", "forward")),
    (("find my latest recruiter email", "find recruiter email", "find recruiter emails", "recruiter emails", "recruiter email"), "find_recruiter_emails", {}, ("send", "reply", "draft", "compose", "delete")),
    (("open gmail", "launch gmail", "go to gmail"), "open_gmail", {}, ("close", "delete")),
    (("wrap up my work", "wrap up my workspace", "save my workstation", "save my work state", "wrap up workspace", "save workstation"), "save_workstation_state", {"name": "latest"}, ()),
    (("resume my work", "resume work", "restore my workstation", "restore my workspace", "restore workstation", "resume workspace"), "restore_workstation_state", {"name": "latest"}, ()),
    (("what time is it", "what's the time", "what is the time", "current time", "tell me the time", "what is today's date", "what's today's date", "today's date", "current date", "what is the date", "what day is it"), "get_current_time", {}, ("time in", "timezone", "time zone", "compared to", "convert")),
    (("cpu usage", "how much ram", "ram is currently"), "get_system_status", {}, ()),
)


class PlannedToolCall:
    def __init__(
        self,
        tool_name: str,
        arguments: Dict[str, Any],
        direct_response: Optional[str] = None,
        routed_by_llm: bool = False,
        llm_tool_call_id: Optional[str] = None,
        raw_assistant_message: Optional[Dict[str, Any]] = None,
        model_tier: Optional[str] = None,
        confidence: float = 1.0,
        used_fallback: bool = False,
        extra_tool_calls: Optional[List["PlannedToolCall"]] = None,
    ):
        self.tool_name = tool_name
        self.arguments = arguments
        self.direct_response = direct_response
        self.routed_by_llm = routed_by_llm
        self.llm_tool_call_id = llm_tool_call_id
        self.raw_assistant_message = raw_assistant_message
        self.model_tier = model_tier
        self.confidence = confidence
        self.used_fallback = used_fallback
        self.extra_tool_calls = list(extra_tool_calls or [])


class IntentRouter:
    """Hybrid deterministic-first intent router."""

    @staticmethod
    def _estimate_complexity(text: str, session_context: Optional[Dict[str, Any]] = None) -> str:
        """Select lightweight ('fast') vs capable ('complex') LLM tier without logging private data."""
        ctx = session_context or {}
        if ctx.get("active_email") or ctx.get("active_email_draft"):
            return "complex"
        lower = text.lower()
        complex_markers = (
            "summarize", "compare", "analyze", "analyse", "draft", "compose",
            "reply", "respond", "what do they want", "what does the sender want",
            "plan ", "research", "explain", "shorter", "rewrite", "critique", "review",
            "recommend", "synthesize", "step by step",
        )
        if any(m in lower for m in complex_markers) or len(text.split()) >= 18:
            return "complex"
        return "fast"

    def route_intent(
        self,
        user_text: str,
        conversation_history: List[Dict[str, str]],
        session_context: Optional[Dict[str, Any]] = None,
        route_meta: Optional[Dict[str, Any]] = None,
        device_id: Optional[str] = None,
    ) -> Tuple[Optional[PlannedToolCall], Optional[str]]:
        """
        Determines the intended tool call and arguments from natural language input.
        Returns a tuple of (PlannedToolCall, direct_text_response).
        """
        clean_text = user_text.strip().rstrip(".?!")

        # 0. Permanent financial-action boundary (deterministic, overrides LLM/fast-path)
        from app.security.financial_guard import is_financial_transaction_text, inspect_tool_call_financial_policy, record_financial_block
        is_fin, fin_reason = is_financial_transaction_text(clean_text)
        if is_fin:
            record_financial_block("intent_router", clean_text)
            if route_meta is not None:
                route_meta.update({"route_type": "blocked", "model_tier": None, "used_fallback": False})
            return None, fin_reason

        # 1. Security policy check for sensitive credential requests
        is_restricted, reason = SecurityInspector.is_query_restricted(clean_text)
        if is_restricted:
            if route_meta is not None:
                route_meta.update({"route_type": "blocked", "model_tier": None, "used_fallback": False})
            return None, reason

        # 2. Fast-path deterministic parsing for high-frequency commands
        fast_call, fast_reply = self.route_fast_path(clean_text)
        if fast_call or fast_reply:
            if route_meta is not None:
                route_meta.update({"route_type": "deterministic", "model_tier": None, "used_fallback": False})
            return fast_call, fast_reply

        # 3. LLM tool-calling / reasoning or deterministic offline fallback
        planned_call, direct_reply, cog_meta = self.route_cognitive_or_fallback(
            clean_text,
            conversation_history,
            session_context=session_context,
            device_id=device_id,
        )
        if route_meta is not None:
            route_meta.update({
                "route_type": cog_meta.get("route_type", "deterministic"),
                "model_tier": cog_meta.get("model_tier"),
                "used_fallback": bool(cog_meta.get("used_fallback", False)),
            })
        return planned_call, direct_reply

    def route_fast_path(self, clean_text: str) -> Tuple[Optional[PlannedToolCall], Optional[str]]:
        """Expose validated Path A fast-path classification cleanly for PathAClassifier."""
        return self._fast_path_parse(clean_text)

    def route_cognitive_or_fallback(
        self,
        clean_text: str,
        conversation_history: List[Dict[str, str]],
        *,
        session_context: Optional[Dict[str, Any]] = None,
        device_id: Optional[str] = None,
    ) -> Tuple[Optional[PlannedToolCall], Optional[str], Dict[str, Any]]:
        """Run LLM routing with ToolSelector pruning, falling back safely and honestly on offline/errors."""
        from app.security.financial_guard import inspect_tool_call_financial_policy, record_financial_block

        complexity = self._estimate_complexity(clean_text, session_context=session_context)
        backend = llm_manager.resolve_active_backend(complexity=complexity)
        llm_attempted = False
        llm_failed = False

        if backend is not None:
            llm_attempted = True
            try:
                llm_call = self._call_llm(
                    clean_text,
                    conversation_history,
                    session_context=session_context,
                    complexity=complexity,
                    device_id=device_id,
                )
                if llm_call:
                    is_fin_tool, fin_tool_reason = inspect_tool_call_financial_policy(
                        llm_call.tool_name, llm_call.arguments, clean_text
                    )
                    if is_fin_tool:
                        record_financial_block("llm_router", f"{clean_text} -> {llm_call.tool_name}")
                        return None, fin_tool_reason, {
                            "route_type": "blocked",
                            "model_tier": llm_call.model_tier or backend.get("tier") or complexity,
                            "used_fallback": False,
                            "complexity": complexity,
                            "reason": "financial_guard_llm_block",
                        }
                    meta = {
                        "route_type": "llm",
                        "model_tier": llm_call.model_tier or backend.get("tier") or complexity,
                        "used_fallback": False,
                        "complexity": complexity,
                        "reason": "llm_direct_reply" if (llm_call.direct_response and not llm_call.tool_name) else f"llm_tool:{llm_call.tool_name}",
                    }
                    if llm_call.direct_response and not llm_call.tool_name:
                        return None, llm_call.direct_response, meta
                    return llm_call, None, meta
                llm_failed = True
            except Exception as ex:
                llm_failed = True
                logger.warning(f"LLM tool calling error, falling back to local heuristic parser: {ex}")

        fallback_call, fallback_reply = self._semantic_parse(clean_text)
        if fallback_call and llm_failed:
            fallback_call.used_fallback = True
        return fallback_call, fallback_reply, {
            "route_type": "llm_fallback" if (llm_failed or llm_attempted) else "deterministic",
            "model_tier": backend.get("tier") if (llm_attempted and backend) else None,
            "used_fallback": bool(llm_failed or llm_attempted),
            "complexity": complexity,
            "reason": "llm_fallback" if llm_attempted else "offline_deterministic",
        }

    def _strip_wake_prefix(self, text: str) -> Tuple[str, str]:
        """Strip leading wake phrase and conversational correction prefixes while preserving original casing."""
        clean = text.strip().rstrip(".?!")
        lower = clean.lower()
        for wp in WAKE_PREFIXES:
            if lower.startswith(wp):
                prefix_len = len(wp)
                clean = clean[prefix_len:].lstrip(", ").strip()
                lower = clean.lower()
                break
        corr = re.match(r"^(?:actually|instead|wait|on\s+second\s+thought|sorry)[,\s]+(.+)$", clean, re.IGNORECASE)
        if corr:
            clean = corr.group(1).strip()
            lower = clean.lower()
        return clean, lower

    @staticmethod
    def _classify_preference(raw_value: str) -> Tuple[str, str]:
        """Map 'remember that I prefer <X>' to the accurate preference category key instead of hardcoding music."""
        val = raw_value.strip(" .?!'\"")
        low = val.lower()
        editors = {
            "vs code": "Visual Studio Code",
            "vscode": "Visual Studio Code",
            "visual studio code": "Visual Studio Code",
            "cursor": "Cursor",
            "pycharm": "PyCharm",
            "sublime": "Sublime Text",
            "neovim": "Neovim",
            "vim": "Vim",
            "intellij": "IntelliJ IDEA",
        }
        if low in editors:
            return "preferred_editor", editors[low]
        browsers = {
            "chrome": "Google Chrome",
            "google chrome": "Google Chrome",
            "edge": "Microsoft Edge",
            "microsoft edge": "Microsoft Edge",
            "firefox": "Firefox",
            "brave": "Brave",
        }
        if low in browsers:
            return "preferred_browser", browsers[low]
        if any(m in low for m in ("spotify", "youtube", "apple music", "yt music", "tidal")):
            return "preferred_music_app", val.title()
        msg_apps = {
            "whatsapp": "WhatsApp Desktop",
            "whatsapp desktop": "WhatsApp Desktop",
            "telegram": "Telegram Desktop",
            "telegram desktop": "Telegram Desktop",
            "teams": "Microsoft Teams",
            "microsoft teams": "Microsoft Teams",
            "sms": "Android SMS",
        }
        if low in msg_apps:
            return "preferred_messaging_app", msg_apps[low]
        slug = re.sub(r"[^a-z0-9]+", "_", low).strip("_")[:32] or "general"
        return f"preference_{slug}", val

    @staticmethod
    def _extract_messaging_call(clean: str) -> Optional[PlannedToolCall]:
        """Deterministically parse natural-language messaging instructions without an LLM call."""
        # Skip multi-step chained clauses (handled by Path B planner/ReAct)
        if re.search(r"\b(?:and\s+then|after\s+that|summarize|read\s+(?:my|the)\s+email)\b", clean, re.IGNORECASE):
            return None

        app_map = {
            "whatsapp": "whatsapp",
            "whats app": "whatsapp",
            "telegram": "telegram",
            "teams": "teams",
            "microsoft teams": "teams",
            "sms": "android_sms",
        }

        # 1. Explicit app verb: "WhatsApp Rahul and tell him I'm sick today", "Telegram Aman hello"
        m_app_verb = re.match(
            r"^(?:please\s+)?(?:on\s+)?(whatsapp|whats\s+app|telegram|teams|microsoft\s+teams)\s+"
            r"(?:to\s+)?([a-zA-Z0-9\s\.\-\+']+?)(?:\s+(?:and\s+tell\s+(?:him|her|them)|saying|that|with\s+message|:|,)\s+(.+))?$",
            clean,
            re.IGNORECASE,
        )
        if m_app_verb:
            raw_app = m_app_verb.group(1).strip().lower()
            app_id = app_map.get(re.sub(r"\s+", " ", raw_app), raw_app)
            c_name = re.sub(r"\b(please|for me|now)\b", "", m_app_verb.group(2), flags=re.IGNORECASE).strip(" .?!'\"")
            body = (m_app_verb.group(3) or "").strip(" .?!'\"") or None
            if c_name and len(c_name.split()) <= 5 and c_name.lower() not in ("chat", "app", "web", "desktop"):
                args: Dict[str, Any] = {"contact_name": c_name, "app_name": app_id, "explicit_app": True}
                if body:
                    args["message_text"] = body
                return PlannedToolCall(tool_name="message_contact", arguments=args)

        # 2. "Send a WhatsApp/Telegram message to Rahul saying ..." or "Message Rahul on WhatsApp saying ..."
        m_send = re.match(
            r"^(?:please\s+)?(?:send\s+(?:a\s+)?)?(?:(whatsapp|whats\s+app|telegram|teams|sms)\s+)?"
            r"(?:message|text|dm)\s+(?:to\s+)?([a-zA-Z0-9\s\.\-\+']+?)"
            r"(?:\s+(?:on|via|through|using)\s+(whatsapp|whats\s+app|telegram|teams|sms))?"
            r"(?:\s+(?:and\s+tell\s+(?:him|her|them)|saying|that|with|:|,)\s+(.+))?$",
            clean,
            re.IGNORECASE,
        )
        if m_send:
            raw_app = (m_send.group(1) or m_send.group(3) or "").strip().lower()
            c_name = re.sub(r"\b(please|for me|now)\b", "", m_send.group(2), flags=re.IGNORECASE).strip(" .?!'\"")
            body = (m_send.group(4) or "").strip(" .?!'\"") or None
            if c_name and len(c_name.split()) <= 5:
                args = {"contact_name": c_name}
                if raw_app:
                    args["app_name"] = app_map.get(re.sub(r"\s+", " ", raw_app), raw_app)
                    args["explicit_app"] = True
                if body:
                    args["message_text"] = body
                return PlannedToolCall(tool_name="message_contact", arguments=args)

        # 2b. "send <message> to <recipient> on/in/via <app>" (also allows leading "open whatsapp and send ...")
        if not any(tok in clean.lower() for tok in ("email", "mail", "gmail")):
            m_direct_to = re.match(
                r"^(?:please\s+)?(?:(?:open\s+)?(?:(whatsapp|whats\s+app|telegram|teams|microsoft\s+teams)\s+(?:and\s+)?))?"
                r"send\s+(.+?)\s+to\s+([a-zA-Z0-9\s\.\-\+']+?)"
                r"(?:\s+(?:on|in|via|through|using)\s+(whatsapp|whats\s+app|telegram|teams|microsoft\s+teams|sms))?$",
                clean,
                re.IGNORECASE,
            )
            if m_direct_to:
                lead_app = (m_direct_to.group(1) or "").strip().lower()
                body = (m_direct_to.group(2) or "").strip(" .?!'\"")
                c_name = re.sub(r"\b(please|for me|now)\b", "", m_direct_to.group(3), flags=re.IGNORECASE).strip(" .?!'\"")
                raw_app = (m_direct_to.group(4) or lead_app or "").strip().lower()
                if (
                    body
                    and body.lower() not in ("a", "an", "message", "a message", "text", "a text", "dm", "a dm")
                    and not re.match(r"^(?:a\s+)?(?:whatsapp|whats\s+app|telegram|teams|sms)\s+(?:message|text)$", body, re.IGNORECASE)
                    and c_name
                    and "@" not in c_name
                    and len(c_name.split()) <= 5
                ):
                    args = {"contact_name": c_name, "message_text": body}
                    if raw_app:
                        args["app_name"] = app_map.get(re.sub(r"\s+", " ", raw_app), raw_app)
                        args["explicit_app"] = True
                    return PlannedToolCall(tool_name="message_contact", arguments=args)

        # 3. Generic "message/text Rahul saying/that ..."
        m_generic = re.match(
            r"^(?:please\s+)?(?:message|text|dm|chat\s+with)\s+([a-zA-Z0-9\s\.\-\+']+?)"
            r"(?:\s+(?:on|via|through|using)\s+(whatsapp|whats\s+app|telegram|teams|sms))?"
            r"(?:\s+(?:and\s+tell\s+(?:him|her|them)|saying|that|with|:|,)\s+(.+))?$",
            clean,
            re.IGNORECASE,
        )
        if m_generic:
            c_name = re.sub(r"\b(please|for me|now)\b", "", m_generic.group(1), flags=re.IGNORECASE).strip(" .?!'\"")
            raw_app = (m_generic.group(2) or "").strip().lower()
            body = (m_generic.group(3) or "").strip(" .?!'\"") or None
            if c_name and len(c_name.split()) <= 5:
                args = {"contact_name": c_name}
                if raw_app:
                    args["app_name"] = app_map.get(re.sub(r"\s+", " ", raw_app), raw_app)
                    args["explicit_app"] = True
                if body:
                    args["message_text"] = body
                return PlannedToolCall(tool_name="message_contact", arguments=args)

        return None

    @staticmethod
    def _match_stop_and_media(lower: str) -> Tuple[bool, Optional[PlannedToolCall], Optional[str]]:
        """Shared matcher for speech stop and media playback controls."""
        if lower in ("stop", "stop talking", "stop speaking", "stop reading", "be quiet", "shut up", "quiet", "cancel", "halt"):
            from app.voice.tts import get_tts_provider
            try:
                get_tts_provider().stop()
            except Exception:
                pass
            return True, None, "Stopped, boss."
        if lower in ("pause", "pause music", "pause the music", "stop music", "stop the music"):
            return True, PlannedToolCall(tool_name="pause_music", arguments={}), None
        if lower in ("resume", "resume music", "resume the music", "unpause"):
            return True, PlannedToolCall(tool_name="resume_music", arguments={}), None
        if any(p in lower for p in ("skip this song", "skip the song", "skip song", "skip track", "next song", "next track")):
            return True, PlannedToolCall(tool_name="skip_music_track", arguments={}), None
        return False, None, None

    @staticmethod
    def _match_volume_controls(lower: str) -> Optional[PlannedToolCall]:
        """Shared matcher for explicit volume adjustments and mute/unmute."""
        vol_match = re.search(r"\b(?:set\s+)?(?:the\s+)?volume\s+(?:to\s+)?(\d{1,3})(?:\s*%)?$", lower)
        if not vol_match:
            vol_match = re.search(r"(?:set\s+)?volume\s+(?:to\s+)?(\d{1,3})(?:\s*%)?", lower)
        if vol_match:
            lvl = min(100, max(0, int(vol_match.group(1))))
            return PlannedToolCall(tool_name="set_volume", arguments={"level": lvl})
        if re.search(r"\bunmute(?:\s+(?:the\s+)?(?:system|volume|audio|sound))?\b", lower):
            return PlannedToolCall(tool_name="mute_volume", arguments={"mute": False})
        if re.search(r"\bmute(?:\s+(?:the\s+)?(?:system|volume|audio|sound))?\b", lower):
            return PlannedToolCall(tool_name="mute_volume", arguments={"mute": True})
        if any(p in lower for p in ("increase the volume", "turn up the volume", "volume up", "volume higher", "turn it up", "louder")):
            return PlannedToolCall(tool_name="adjust_volume", arguments={"delta": 10, "direction": "higher"})
        if any(p in lower for p in ("decrease the volume", "lower the volume", "volume lower", "volume slightly lower", "slightly lower", "turn down the volume", "volume down", "turn it down", "softer")):
            return PlannedToolCall(tool_name="adjust_volume", arguments={"delta": -10, "direction": "lower"})
        return None

    @staticmethod
    def _match_security_and_hardware(lower: str) -> Tuple[bool, Optional[PlannedToolCall], Optional[str]]:
        """Shared matcher for lock/unlock boundaries, Bluetooth, screenshot, time, and status."""
        if re.search(r"\b(?:unlock|un-lock)\s+(?:the\s+|my\s+)?(?:computer|device|pc|workstation|screen|desktop|windows)\b", lower):
            return True, None, (
                "Boss, for your security, DADUS cannot unlock your computer via voice. "
                "Windows requires hardware biometric (Windows Hello) or password authentication directly on the lock screen."
            )
        if re.search(r"\b(?:lock|secure)\s+(?:the\s+|my\s+)?(?:computer|device|pc|workstation|screen|desktop|windows)\b", lower):
            return True, PlannedToolCall(tool_name="lock_device", arguments={}), None
        if re.search(r"\b(?:turn|switch)\s+(on|off)\s+bluetooth\b|\b(enable|disable)\s+bluetooth\b|\bbluetooth\s+(on|off)\b|\b(?:open|launch)\s+bluetooth(?:\s+settings)?\b", lower):
            enable_bt = not any(w in lower for w in ("off", "disable"))
            return True, PlannedToolCall(tool_name="toggle_bluetooth", arguments={"enable": enable_bt}), None
        if lower in ("take a screenshot", "take screenshot", "capture screen", "capture the screen", "screenshot") or "screenshot" in lower or "capture screen" in lower:
            if any(p in lower for p in ("screenshot", "capture screen", "capture the screen")):
                return True, PlannedToolCall(tool_name="take_screenshot", arguments={}), None
        return False, None, None

    @staticmethod
    def _match_alarms_and_task_lists(clean: str, lower: str, *, include_modify: bool) -> Optional[PlannedToolCall]:
        """Shared matcher for alarms, daily briefing, and pending task listing."""
        if include_modify:
            mod_alarm_match = re.search(r"\b(?:change|modify|reschedule|move|update)\s+(?:the\s+|my\s+)?alarm(?:\s+to|\s+for|\s+at)\s+(.+)", clean, re.IGNORECASE)
            if mod_alarm_match:
                return PlannedToolCall(tool_name="modify_alarm", arguments={"new_time": mod_alarm_match.group(1).strip(" .?!'\"")})
        if any(p in lower for p in ("list alarms", "show my alarms", "show alarms", "my alarms", "what alarms do i have", "check alarms", "do i have any alarms")):
            return PlannedToolCall(tool_name="list_alarms", arguments={"status": "scheduled"})
        if any(p in lower for p in ("cancel all alarms", "delete all alarms", "clear all alarms", "turn off all alarms")):
            return PlannedToolCall(tool_name="cancel_alarm", arguments={"cancel_all": True})
        cancel_alarm_match = re.search(r"\b(?:cancel|turn off|stop|delete|remove|clear)\s+(?:the\s+|my\s+)?alarm(?:\s+(?:for|at)\s+(.+))?", clean, re.IGNORECASE)
        if cancel_alarm_match:
            t_arg = cancel_alarm_match.group(1).strip(" .?!'\"") if cancel_alarm_match.group(1) else None
            return PlannedToolCall(tool_name="cancel_alarm", arguments={"time": t_arg})
        set_alarm_match = re.search(r"\b(?:set|schedule|create)\s+(?:an?\s+)?alarm(?:\s+for me)?(?:\s+(?:for|at)\s+(.+))?", clean, re.IGNORECASE)
        if set_alarm_match:
            return PlannedToolCall(tool_name="set_alarm", arguments={"time": (set_alarm_match.group(1) or "").strip(" .?!'\"")})
        wake_match = re.search(r"\bwake me up(?:\s+tomorrow)?(?:\s+at|\s+for|\s+in)?\s+(.+)", clean, re.IGNORECASE)
        if wake_match:
            time_raw = wake_match.group(1).strip(" .?!'\"")
            if "tomorrow" in lower and "tomorrow" not in time_raw.lower():
                time_raw = f"tomorrow at {time_raw}"
            return PlannedToolCall(tool_name="set_alarm", arguments={"time": time_raw})
        if any(p in lower for p in ("morning briefing", "daily briefing", "give me my briefing", "my briefing")):
            return PlannedToolCall(tool_name="get_daily_briefing", arguments={})
        if any(p in lower for p in ("what are my tasks today", "what tasks do i have today", "tasks today", "my tasks", "list tasks", "show tasks", "show my tasks")):
            return PlannedToolCall(tool_name="list_tasks", arguments={"status": "pending"})
        return None

    @staticmethod
    def _match_reminders(clean: str, lower: str, *, include_delete: bool, strict_fast_path: bool) -> Optional[PlannedToolCall]:
        """Shared matcher for reminder creation, modification, listing, and (offline) deletion."""
        mod_rem = re.search(
            r"\b(?:change|modify|move|reschedule|update)\s+(?:(?:that|this|the|my)\s+)?(?:(.+?)\s+)?reminder(?:\s+to|\s+for|\s+at)\s+(.+)",
            clean,
            re.IGNORECASE,
        )
        if mod_rem:
            rem_ref = (mod_rem.group(1) or "").strip(" .?!'\"") or None
            return PlannedToolCall(tool_name="modify_reminder", arguments={"new_time": mod_rem.group(2).strip(" .?!'\""), "reminder_id_or_title": rem_ref})
        if include_delete:
            del_rem = re.search(r"\b(?:delete|remove|cancel)\s+(?:the\s+|my\s+)?reminder\s+(.+)", clean, re.IGNORECASE)
            if del_rem:
                return PlannedToolCall(tool_name="delete_reminder", arguments={"reminder_id_or_title": del_rem.group(1).strip(" .?!'\"")})
        if strict_fast_path:
            create_rem = re.search(
                r"\b(?:create|set|add)\s+(?:a\s+)?reminder(?:\s+to\s+(.+?))?(?:\s+(?:for|at|on)\s+(.+))?$",
                clean,
                re.IGNORECASE,
            )
            if create_rem:
                return PlannedToolCall(
                    tool_name="create_reminder",
                    arguments={"title": (create_rem.group(1) or "").strip(" .?!'\""), "time": (create_rem.group(2) or "").strip(" .?!'\"")},
                )
        rec_rem = re.search(
            r"\bremind\s+me\s+(every\s+day\s+at\s+[0-9:\sAPMapm]+|daily\s+at\s+[0-9:\sAPMapm]+|every\s+morning\s+at\s+[0-9:\sAPMapm]+)\s+to\s+(.+)",
            clean,
            re.IGNORECASE,
        )
        if rec_rem:
            return PlannedToolCall(tool_name="create_reminder", arguments={"title": rec_rem.group(2).strip(" .?!'\""), "time": rec_rem.group(1).strip()})
        nat_pattern = (
            r"\bremind\s+me\s+(?:(tomorrow(?:\s+at\s+[0-9:\sAPMapm]+)?|today(?:\s+at\s+[0-9:\sAPMapm]+)?|at\s+[0-9:\sAPMapm]+|in\s+\d+\s+(?:minute|minutes|min|mins|hour|hours|hr|hrs))\s+)?to\s+(.+?)(?:\s+(tomorrow(?:\s+at\s+[0-9:\sAPMapm]+)?|today(?:\s+at\s+[0-9:\sAPMapm]+)?|at\s+[0-9:\sAPMapm]+|in\s+\d+\s+(?:minute|minutes|min|mins|hour|hours|hr|hrs)))?$"
            if strict_fast_path
            else r"remind\s+me\s+(?:at\s+([0-9:\sAPMapm]+)\s+)?to\s+(.+?)(?:\s+(?:at|for)\s+([0-9a-zA-Z:\s]+))?$"
        )
        nat_rem = re.search(nat_pattern, clean, re.IGNORECASE)
        if nat_rem:
            t_raw = (nat_rem.group(1) or nat_rem.group(3) or "").strip(" .?!'\"")
            if strict_fast_path:
                t_raw = re.sub(r"^(?:at)\s+", "", t_raw, flags=re.IGNORECASE).strip()
            return PlannedToolCall(tool_name="create_reminder", arguments={"title": (nat_rem.group(2) or "").strip(" .?!'\""), "time": t_raw})
        if strict_fast_path and lower in ("remind me", "set reminder", "set a reminder", "add reminder", "add a reminder", "create reminder", "create a reminder"):
            return PlannedToolCall(tool_name="create_reminder", arguments={"title": "", "time": ""})
        if any(p in lower for p in ("list reminders", "show reminders", "show my reminders", "my reminders")):
            return PlannedToolCall(tool_name="list_reminders", arguments={"status": "pending"})
        return None

    @staticmethod
    def _match_app_lifecycle(clean: str, lower: str, *, strict_fast_path: bool) -> Optional[PlannedToolCall]:
        """Shared deterministic open_app and close_app matcher."""
        open_pat = (
            r"^(?:open|launch|start|bring up)\s+(?:the\s+|my\s+|google\s+)?([a-zA-Z0-9\s\.\-_]+)$"
            if strict_fast_path
            else r"\b(?:open|launch|start|run|bring up)\s+(?:the\s+|my\s+|google\s+)?([a-zA-Z0-9\s\.\-_]+)"
        )
        open_match = re.search(open_pat, clean, re.IGNORECASE)
        if open_match:
            cand = open_match.group(1).strip(" .?!'\"")
            cand_clean = re.sub(r"\b(please|for me|app|application)\b", "", cand, flags=re.IGNORECASE).strip(" .?!'\"")
            blocked_tokens = ("and", "with", "project", "github", "task", "file", "reminder", "alarm", "music", "song", "camera", "gallery", "photo", "picture", "video", "briefing", "coding", "use for", "downloaded", "contact")
            if cand_clean and (not strict_fast_path or not any(w in cand_clean.lower() for w in blocked_tokens)):
                from app.memory.memory import memory_store
                if cand_clean.lower() in ("code editor", "editor", "ide"):
                    cand_clean = (memory_store.get_preferred_code_editor() if strict_fast_path else None) or "Visual Studio Code"
                elif cand_clean.lower() in ("browser", "web browser"):
                    cand_clean = (memory_store.get_preferred_browser() if strict_fast_path else None) or "Google Chrome"
                if not strict_fast_path and (cand_clean.lower().startswith("music") or cand_clean.lower() == "song"):
                    cand_clean = ""
                if cand_clean:
                    if strict_fast_path and llm_manager.resolve_active_backend() is not None:
                        from app.tools.apps import AppDetector, WEB_APP_URLS
                        if not (AppDetector.find_app(cand_clean) or cand_clean.lower() in WEB_APP_URLS):
                            return None
                    formatted_name = cand_clean.title() if len(cand_clean) > 4 else cand_clean.upper()
                    return PlannedToolCall(tool_name="open_app", arguments={"app_name": formatted_name})

        close_pat = (
            r"^(?:please\s+)?(?:close|quit|exit|kill|terminate)\s+(?:the\s+|my\s+|google\s+)?([a-zA-Z0-9\s\.\-_]+)$"
            if strict_fast_path
            else r"\b(?:close|quit|exit|kill|terminate)\s+(?:the\s+|google\s+)?([a-zA-Z0-9\s\.\-_]+)"
        )
        close_match = re.search(close_pat, clean, re.IGNORECASE)
        if close_match:
            cand = close_match.group(1).strip(" .?!'\"")
            cand_clean = re.sub(r"\b(please|for me|now|app|application)\b", "", cand, flags=re.IGNORECASE).strip(" .?!'\"")
            excluded = {
                "window", "tab", "system", "it", "that", "this", "music", "song",
                "alarm", "alarms", "reminder", "reminders", "task", "tasks",
                "email", "thread", "chat", "discussion",
            }
            if cand_clean and cand_clean.lower() not in excluded and not any(
                w in cand_clean.lower().split() for w in ("and", "with", "alarm", "alarms", "reminder", "reminders", "task", "tasks", "contact")
            ):
                if strict_fast_path and llm_manager.resolve_active_backend() is not None:
                    from app.tools.apps import AppDetector, WEB_APP_URLS
                    known_close_aliases = {
                        "chrome", "google chrome", "vs code", "vscode", "visual studio code",
                        "spotify", "notepad", "calculator", "edge", "microsoft edge",
                    }
                    if not (
                        cand_clean.lower() in known_close_aliases
                        or AppDetector.find_app(cand_clean)
                        or cand_clean.lower() in WEB_APP_URLS
                    ):
                        return None
                formatted_name = cand_clean.title() if len(cand_clean) > 4 else cand_clean.upper()
                return PlannedToolCall(tool_name="close_app", arguments={"app_name": formatted_name})
        return None

    def _fast_path_parse(self, text: str) -> Tuple[Optional[PlannedToolCall], Optional[str]]:
        """Deterministic resolution for high-frequency unambiguous operations without invoking an LLM."""
        clean, lower = self._strip_wake_prefix(text)

        if lower in _EXACT_GREETINGS:
            return None, _EXACT_GREETINGS[lower]

        matched_sm, sm_call, sm_reply = self._match_stop_and_media(lower)
        if matched_sm:
            return sm_call, sm_reply

        if lower in ("open", "launch", "start"):
            return PlannedToolCall(tool_name="open_app", arguments={"app_name": ""}), None
        if lower in ("call", "dial", "phone"):
            return PlannedToolCall(tool_name="call_contact", arguments={"contact_name": ""}), None
        if lower in ("send email", "send an email", "write email", "write an email"):
            return None, "Boss, who should I send the email to and what should it say?"
        if lower in ("system status", "computer status", "check system status"):
            return PlannedToolCall(tool_name="get_system_status", arguments={}), None

        # Compound & direct explicit shortcuts
        if m := re.search(r"open\s+youtube\s+and\s+(?:play|put\s+on|listen\s+to)\s+(?:song\s+)?(.+)", clean, re.IGNORECASE):
            song = re.sub(r"\s+(?:song|track|video)\s*$", "", m.group(1).strip(" .?!'\""), flags=re.IGNORECASE).strip()
            return PlannedToolCall(tool_name="play_music", arguments={"song": song, "application": "YouTube"}), None
        if m := re.search(r"open\s+spotify\s+and\s+(?:play|put\s+on|listen\s+to)\s+(?:song\s+)?(.+)", clean, re.IGNORECASE):
            song = re.sub(r"\s+(?:song|track)\s*$", "", m.group(1).strip(" .?!'\""), flags=re.IGNORECASE).strip()
            return PlannedToolCall(tool_name="play_music", arguments={"song": song, "application": "Spotify"}), None
        if m := re.search(r"(?:play|put on)\s+(.+?)\s+on\s+(spotify|youtube)", clean, re.IGNORECASE):
            return PlannedToolCall(tool_name="play_music", arguments={"song": m.group(1).strip(" .?!'\"").title(), "application": m.group(2).strip(" .?!'\"").title()}), None
        if m := re.search(r"open\s+youtube\s+and\s+search\s+(?:for\s+)?(.+)", clean, re.IGNORECASE):
            return PlannedToolCall(tool_name="search_youtube", arguments={"query": m.group(1).strip(" .?!'\"")}), None
        if m := re.search(r"open\s+(?:google\s+)?(?:chrome|browser|edge|firefox)\s+and\s+search\s+(?:for\s+)?(.+)", clean, re.IGNORECASE):
            return PlannedToolCall(tool_name="search_web", arguments={"query": m.group(1).strip(" .?!'\"")}), None

        # Memory-backed coding/music app shortcuts
        if any(p in lower for p in ("application i use for coding", "app i use for coding", "app for coding", "what i use to code", "my coding app", "my code editor")):
            from app.memory.memory import memory_store
            return PlannedToolCall(tool_name="open_app", arguments={"app_name": memory_store.get_preferred_code_editor() or "Visual Studio Code"}), None
        if any(p in lower for p in ("open my music application", "open music app", "open my music app", "open music")):
            from app.memory.memory import memory_store
            return PlannedToolCall(tool_name="open_app", arguments={"app_name": memory_store.get_preferred_music_app() or "Spotify"}), None

        matched_sec, sec_call, sec_reply = self._match_security_and_hardware(lower)
        if matched_sec:
            return sec_call, sec_reply

        if alarm_call := self._match_alarms_and_task_lists(clean, lower, include_modify=False):
            return alarm_call, None

        if re.search(r"\b(?:open|launch)\s+(?:the\s+)?camera(?:\s+and\s+(?:take|snap|shoot)\s+(?:a\s+)?(?:picture|photo))?\b", lower) or lower in ("open camera", "open the camera", "take a picture", "take a photo", "capture a photo"):
            return PlannedToolCall(tool_name="open_camera", arguments={"mode": "photo"}), None

        cal_match = re.search(r"\b(?:create|add|schedule)\s+(?:a\s+)?calendar\s+event(?:\s+(?:for|called|named)?\s+([^,]+?))?(?:\s+(?:at|on|for)\s+([0-9a-zA-Z\s:]+))?$", clean, re.IGNORECASE)
        if cal_match or any(p in lower for p in ("create a calendar event", "create calendar event", "add calendar event", "add event to calendar", "new calendar event")):
            return PlannedToolCall(tool_name="create_schedule_item", arguments={"title": (cal_match.group(1).strip(" .?!'\"") if cal_match and cal_match.group(1) else ""), "start_time": (cal_match.group(2).strip(" .?!'\"") if cal_match and cal_match.group(2) else "")}), None

        if rem_call := self._match_reminders(clean, lower, include_delete=False, strict_fast_path=True):
            return rem_call, None

        if (pdf_match := re.search(r"\b(?:find|locate|search|open)\s+(?:my\s+)?downloaded\s+(?:([a-zA-Z0-9_\-\s]+?)\s+)?(?:pdf|file)\b", lower)) or "downloaded pdf" in lower:
            topic = pdf_match.group(1).strip() if (pdf_match and pdf_match.group(1)) else ""
            return PlannedToolCall(tool_name="search_files", arguments={"query": f"{topic} .pdf".strip() if topic else "latest .pdf"}), None

        for phrases, tname, targs, blocked in _FAST_PHRASE_TOOLS:
            if blocked and any(re.search(rf"\b{re.escape(b)}\b", lower) for b in blocked):
                continue
            if any(re.search(rf"\b{re.escape(p)}\b", lower) for p in phrases):
                return PlannedToolCall(tool_name=tname, arguments=dict(targs)), None

        if vol_call := self._match_volume_controls(lower):
            return vol_call, None

        if m := re.search(r"^remember\s+that\s+i\s+prefer\s+([a-zA-Z0-9_\s\.\-]+)$", clean, re.IGNORECASE):
            pref_key, pref_val = self._classify_preference(m.group(1))
            return PlannedToolCall(tool_name="store_memory", arguments={"key": pref_key, "value": pref_val, "category": "preference"}), None

        if m := re.search(r"\b(?:find|search|lookup|look up)\s+(?:my\s+)?contact\s+([a-zA-Z\s]+)", clean, re.IGNORECASE):
            return PlannedToolCall(tool_name="find_contact", arguments={"contact_name": m.group(1).strip(" .?!'\"")}), None

        if m := re.match(r"^(?:please\s+)?(?:call|phone|dial|make\s+a\s+call\s+to)\s+([a-zA-Z0-9\s\.\-\+]+)$", clean, re.IGNORECASE):
            c_name = re.sub(r"\b(please|for me|now)\b", "", m.group(1), flags=re.IGNORECASE).strip(" .?!'\"")
            if c_name and len(c_name.split()) <= 5 and " and " not in f" {c_name.lower()} ":
                if llm_manager.resolve_active_backend() is None or sum(ch.isdigit() for ch in c_name) >= 7:
                    return PlannedToolCall(tool_name="call_contact", arguments={"contact_name": c_name}), None
                from app.tools.contacts import find_matching_contacts
                if find_matching_contacts(c_name):
                    return PlannedToolCall(tool_name="call_contact", arguments={"contact_name": c_name}), None

        if fast_msg := self._extract_messaging_call(clean):
            return fast_msg, None

        if app_call := self._match_app_lifecycle(clean, lower, strict_fast_path=True):
            return app_call, None

        return None, None

    def _call_llm(
        self,
        user_text: str,
        conversation_history: List[Dict[str, str]],
        session_context: Optional[Dict[str, Any]] = None,
        complexity: str = "standard",
        device_id: Optional[str] = None,
    ) -> Optional[PlannedToolCall]:
        """Invoke configured LLM backend (Cloud BYOK or Local Ollama) with dynamically selected function tools."""
        messages = [{
            "role": "system",
            "content": get_system_prompt(session_context=session_context, user_query=user_text),
        }]
        recent_history = list(conversation_history[-8:])
        for msg in recent_history:
            messages.append({"role": msg["role"], "content": msg["content"]})
        if (
            not recent_history
            or recent_history[-1].get("role") != "user"
            or (recent_history[-1].get("content") or "").strip() != (user_text or "").strip()
        ):
            messages.append({"role": "user", "content": user_text})

        tools = tool_registry.select_openai_tools(
            query=user_text,
            session_context=session_context,
            device_id=device_id,
            complexity=complexity,
        )
        backend = llm_manager.resolve_active_backend(complexity=complexity)
        model_tier = backend.get("tier") if backend else complexity
        with llm_manager.complexity_tier(complexity):
            response = llm_manager.chat_completion(
                messages=messages,
                tools=tools if tools else None,
            )

        choice = response.choices[0].message
        if getattr(choice, "tool_calls", None):
            parsed_calls: List[PlannedToolCall] = []
            raw_tc_list: List[Dict[str, Any]] = []
            for tc_idx, tc in enumerate(choice.tool_calls):
                tc_id = getattr(tc, "id", None) or f"call_{tc_idx + 1}"
                tc_name = tc.function.name
                raw_args = tc.function.arguments or "{}"
                try:
                    targs = json.loads(raw_args) if isinstance(raw_args, str) else dict(raw_args)
                    if not isinstance(targs, dict):
                        raise json.JSONDecodeError("Arguments must be a JSON object", str(raw_args), 0)
                except (json.JSONDecodeError, TypeError, ValueError):
                    logger.warning(f"LLM returned malformed JSON arguments for {tc_name}: {raw_args!r}")
                    return PlannedToolCall(
                        tool_name="",
                        arguments={},
                        direct_response=f"Boss, I received malformed parameters for '{tc_name}'. Please rephrase that request concisely.",
                        routed_by_llm=True,
                        model_tier=model_tier,
                    )
                raw_tc_list.append({
                    "id": tc_id,
                    "type": "function",
                    "function": {"name": tc_name, "arguments": raw_args}
                })
                parsed_calls.append(PlannedToolCall(
                    tool_name=tc_name,
                    arguments=targs,
                    routed_by_llm=True,
                    llm_tool_call_id=tc_id,
                    model_tier=model_tier,
                ))

            primary = parsed_calls[0]
            primary.raw_assistant_message = {
                "role": "assistant",
                "content": choice.content or "",
                "tool_calls": raw_tc_list,
            }
            primary.extra_tool_calls = parsed_calls[1:]
            return primary

        if getattr(choice, "content", None):
            return PlannedToolCall(
                tool_name="",
                arguments={},
                direct_response=choice.content.strip(),
                routed_by_llm=True,
                model_tier=model_tier,
            )

        return None

    def _semantic_parse(self, text: str) -> Tuple[Optional[PlannedToolCall], Optional[str]]:
        """Maps natural language intent to concrete tool execution calls."""
        from app.memory.memory import memory_store

        clean, lower = self._strip_wake_prefix(text)

        # Conversational guidance and dynamic synthesis
        from app.agent.conversational import ConversationalSynthesizer
        conv_reply = ConversationalSynthesizer.synthesize_response(clean)
        if conv_reply:
            return None, conv_reply

        # Memory storage & preferences
        mem_prefer_match = re.search(r"remember\s+that\s+i\s+prefer\s+([a-zA-Z0-9_\s\.\-]+)", clean, re.IGNORECASE)
        if mem_prefer_match:
            pref_key, pref_val = self._classify_preference(mem_prefer_match.group(1))
            return PlannedToolCall(
                tool_name="store_memory",
                arguments={"key": pref_key, "value": pref_val, "category": "preference"}
            ), None

        mem_learn_match = re.search(r"remember\s+(?:that\s+)?(?:i\s+am|i'm)\s+learning\s+([a-zA-Z0-9_\s#+]+)", clean, re.IGNORECASE)
        if mem_learn_match:
            tech = mem_learn_match.group(1).strip(" .?!'\"")
            return PlannedToolCall(
                tool_name="store_memory",
                arguments={"key": "learning", "value": tech, "category": "topic"}
            ), None

        browser_match = re.search(r"(?:remember\s+(?:that\s+)?)?(?:my\s+)?preferred\s+browser\s+(?:is\s+)?([a-zA-Z0-9\s]+)", clean, re.IGNORECASE)
        if browser_match and "what" not in lower:
            b = browser_match.group(1).strip(" .?!'\"").title()
            if "Chrome" in b:
                b = "Google Chrome"
            return PlannedToolCall(
                tool_name="store_memory",
                arguments={"key": "preferred_browser", "value": b, "category": "preference"}
            ), None

        mem_match = re.search(r"remember\s+(?:that\s+)?(.+)", clean, re.IGNORECASE)
        if mem_match and "schedule" not in lower and "remind" not in lower:
            content = mem_match.group(1).strip(" .?!'\"")
            return PlannedToolCall(
                tool_name="store_memory",
                arguments={"key": "user_note", "value": content, "category": "fact"}
            ), None

        forget_match = re.search(r"forget\s+(?:that\s+i\s+prefer\s+|that\s+)?([a-zA-Z0-9_\s]+)", clean, re.IGNORECASE)
        if forget_match:
            target = forget_match.group(1).strip(" .?!'\"")
            key = "preferred_music_app" if "spotify" in target.lower() or "music" in target.lower() else target
            return PlannedToolCall(tool_name="forget_memory", arguments={"key": key}), None

        # Conversational memory recall
        mem_answer = memory_store.answer_memory_query(clean)
        if mem_answer:
            return None, mem_answer

        # Speech stop & media playback
        matched_sm, sm_call, sm_reply = self._match_stop_and_media(lower)
        if matched_sm:
            return sm_call, sm_reply

        vol_call = self._match_volume_controls(lower)
        if vol_call:
            return vol_call, None

        # Alarms, task lists & daily briefing
        alarm_or_list = self._match_alarms_and_task_lists(clean, lower, include_modify=True)
        if alarm_or_list:
            return alarm_or_list, None

        task_create_match = re.search(r"(?:create|add)\s+(?:a\s+)?task\s+(?:to\s+)?(.+)", clean, re.IGNORECASE)
        if task_create_match:
            task_title = task_create_match.group(1).strip(" .?!'\"")
            return PlannedToolCall(tool_name="create_task", arguments={"title": task_title, "priority": "medium"}), None

        comp_task_match = re.search(r"(?:complete|finish|mark)\s+task\s+([0-9a-zA-Z\s]+)", clean, re.IGNORECASE)
        if comp_task_match:
            return PlannedToolCall(tool_name="complete_task", arguments={"task_id_or_title": comp_task_match.group(1).strip()}), None

        del_task_match = re.search(r"(?:delete|remove|clear|drop)\s+(?:the\s+|my\s+)?task\s+(.+)", clean, re.IGNORECASE)
        if del_task_match:
            task_target = del_task_match.group(1).strip(" .?!'\"")
            return PlannedToolCall(tool_name="delete_task", arguments={"task_id_or_title": task_target}), None

        rem_call = self._match_reminders(clean, lower, include_delete=True, strict_fast_path=False)
        if rem_call:
            return rem_call, None

        # Developer workflows & project operations
        if any(p in lower for p in ["application i use for coding", "app i use for coding", "app for coding", "what i use to code", "my coding app", "my code editor"]):
            editor = memory_store.get_preferred_code_editor() or "Visual Studio Code"
            return PlannedToolCall(tool_name="open_app", arguments={"app_name": editor}), None

        if "github" in lower and any(p in lower for p in ["project", "repo", "repository", "open its"]):
            project_match = re.search(r"(?:find|open)\s+(?:my\s+)?([a-zA-Z0-9_\s]+?)(?:\s+project)?(?:'s|\s+and\s+open|\s+open|\s+its)?\s+github", clean, re.IGNORECASE)
            proj_name = project_match.group(1).strip() if project_match else ""
            if proj_name.lower() in ["my", "the", ""]:
                return None, "Boss, which project's GitHub repository would you like me to open?"
            return PlannedToolCall(tool_name="open_project_github", arguments={"project_name": proj_name}), None

        proj_open_match = re.search(r"find\s+(?:my\s+)?([a-zA-Z0-9_\s]+?)(?:\s+project)?\s+and\s+open(?:\s+it)?\s+in\s+([a-zA-Z0-9\s]+)", clean, re.IGNORECASE)
        if proj_open_match:
            p_name = proj_open_match.group(1).strip()
            p_editor = proj_open_match.group(2).strip()
            if "code" in p_editor.lower():
                p_editor = "Visual Studio Code"
            return PlannedToolCall(tool_name="find_project_and_open", arguments={"project_name": p_name, "editor": p_editor}), None

        open_proj_match = re.search(r"open\s+(?:my\s+)?([a-zA-Z0-9_\s]+?)\s+project", clean, re.IGNORECASE)
        if open_proj_match:
            p_name = open_proj_match.group(1).strip()
            return PlannedToolCall(tool_name="find_project_and_open", arguments={"project_name": p_name, "editor": "Visual Studio Code"}), None

        # File searches (single-action only; compound workflows go to planner / adaptive ReAct)
        is_compound_file_flow = any(
            v in lower
            for v in ("read ", "summarize", "summary", "create ", "save ", "write ", "separate document", "and tell", "and then")
        )
        if not is_compound_file_flow and "latest" in lower and any(ext in lower for ext in ["pdf", "file", "doc", "document", "sheet", "report"]):
            pattern = "*.pdf" if "pdf" in lower else clean
            return PlannedToolCall(tool_name="search_files", arguments={"query": pattern, "document_only": True}), None

        # Search queries
        yt_search = re.search(r"search\s+youtube\s+for\s+(.+)", lower)
        if yt_search:
            return PlannedToolCall(tool_name="search_youtube", arguments={"query": yt_search.group(1).strip()}), None

        web_search = re.search(r"search\s+(?:the\s+web\s+|google\s+)?for\s+(.+)", lower)
        if web_search:
            return PlannedToolCall(tool_name="search_web", arguments={"query": web_search.group(1).strip()}), None

        # Contacts & communication
        call_match = re.search(r"^(?:please\s+)?(?:call|phone|make\s+a\s+call\s+to|dial)\s+(.+)", clean, re.IGNORECASE)
        if call_match:
            c_name = call_match.group(1).strip(" .?!'\"")
            c_name = re.sub(r"\b(please|for me|now)\b", "", c_name, flags=re.IGNORECASE).strip(" .?!'\"")
            if c_name:
                return PlannedToolCall(tool_name="call_contact", arguments={"contact_name": c_name}), None

        msg_call = self._extract_messaging_call(clean)
        if msg_call:
            return msg_call, None

        msg_match = re.search(r"^(?:please\s+)?(?:message|text|send\s+a\s+message\s+to|chat\s+with)\s+(.+)", clean, re.IGNORECASE)
        if msg_match:
            c_name = msg_match.group(1).strip(" .?!'\"")
            c_name = re.sub(r"\b(please|for me|now)\b", "", c_name, flags=re.IGNORECASE).strip(" .?!'\"")
            if c_name:
                return PlannedToolCall(tool_name="message_contact", arguments={"contact_name": c_name}), None

        if any(p in lower for p in ["list contacts", "show contacts", "my contacts", "who are my contacts", "all contacts"]):
            return PlannedToolCall(tool_name="list_contacts", arguments={}), None

        # Add contact
        add_contact_match = re.search(r"\b(?:add|create|save)\s+contact\s+([a-zA-Z\s]+?)\s+(?:with\s+)?(?:phone|number|mobile)?\s*([+0-9\s\-]{7,20})", clean, re.IGNORECASE)
        if add_contact_match:
            c_name = add_contact_match.group(1).strip()
            c_phone = add_contact_match.group(2).strip()
            return PlannedToolCall(tool_name="add_contact", arguments={"name": c_name, "phone": c_phone}), None

        # Delete contact
        del_contact_match = re.search(r"\b(?:delete|remove)\s+(?:the\s+|my\s+)?contact\s+(.+)", clean, re.IGNORECASE)
        if del_contact_match:
            c_name = del_contact_match.group(1).strip(" .?!'\"")
            return PlannedToolCall(tool_name="delete_contact", arguments={"contact_name_or_id": c_name}), None

        # Import contacts
        if any(p in lower for p in ["import contacts", "import my contacts", "load contacts"]):
            return PlannedToolCall(tool_name="import_contacts", arguments={}), None

        # Application lifecycle
        if any(p in lower for p in ("list installed apps", "show installed apps", "what apps are installed", "list my apps", "installed applications")):
            return PlannedToolCall(tool_name="list_installed_apps", arguments={}), None

        app_call = self._match_app_lifecycle(clean, lower, strict_fast_path=False)
        if app_call:
            return app_call, None

        # Music playback
        music_on_match = re.search(r"(?:play|put on)\s+(.+?)\s+on\s+([a-zA-Z0-9\s]+)", clean, re.IGNORECASE)
        if music_on_match:
            song = music_on_match.group(1).strip(" .?!'\"").title()
            app = music_on_match.group(2).strip(" .?!'\"").title()
            return PlannedToolCall(tool_name="play_music", arguments={"song": song, "application": app}), None

        music_match = re.search(r"(?:play|put on)\s+(.+)", clean, re.IGNORECASE)
        if music_match:
            raw_song = music_match.group(1).strip(" .?!'\"")
            if raw_song.lower() in ["music", "some music"]:
                raw_song = "relaxing music"
            return PlannedToolCall(tool_name="play_music", arguments={"song": raw_song.title(), "application": None}), None

        # Scheduling
        if "schedule" in lower:
            target_date = "tomorrow" if "tomorrow" in lower else "today"
            return PlannedToolCall(tool_name="get_today_schedule", arguments={"target_date": target_date}), None

        sched_add = re.search(r"(?:add|schedule)\s+(.+?)\s+(?:at|for)\s+([0-9:\sAPMapm]+)", clean, re.IGNORECASE)
        if sched_add:
            title = sched_add.group(1).strip(" .?!'\"").title()
            stime = sched_add.group(2).strip(" .?!'\"")
            return PlannedToolCall(tool_name="create_schedule_item", arguments={"title": title, "start_time": stime}), None

        # Hardware diagnostics, screen capture, time, lock & Bluetooth
        matched_sec, sec_call, sec_reply = self._match_security_and_hardware(lower)
        if matched_sec:
            return sec_call, sec_reply

        if any(q in lower for q in ("what time", "what is the time", "what's the time", "current time", "the time", "tell me the time")):
            return PlannedToolCall(tool_name="get_current_time", arguments={}), None

        if any(p in lower for p in ("system status", "computer status", "cpu usage", "how much ram", "ram is currently", "ram used")):
            return PlannedToolCall(tool_name="get_system_status", arguments={}), None

        # Log cleanup operations (safe two-phase confirmation)
        if any(p in lower for p in ["delete the logs", "clean up the logs", "clean the logs", "clear the logs", "clean logs", "delete logs", "clear logs"]):
            return PlannedToolCall(tool_name="clean_logs", arguments={}), None

        # Intelligent Gmail operations
        if any(p in lower for p in ["go to gmail", "open gmail", "launch gmail", "check gmail", "view gmail"]):
            return PlannedToolCall(tool_name="open_gmail", arguments={}), None

        email_search_match = re.search(
            r"\b(?:find|search|check|get|read)\s+(?:the\s+|my\s+)?(?:latest\s+)?emails?\s+(?:from|about|regarding|matching)\s+(.+)",
            clean,
            re.IGNORECASE,
        )
        if email_search_match:
            return PlannedToolCall(tool_name="search_emails", arguments={"query": email_search_match.group(1).strip(" .?!'\"")}), None

        if "recruiter" in lower or ("job" in lower and any(w in lower for w in ["email", "reply", "response", "replies", "update"])):
            return PlannedToolCall(tool_name="find_recruiter_emails", arguments={}), None

        if any(p in lower for p in ["open that conversation", "open the conversation", "open that email", "open this thread"]):
            return PlannedToolCall(tool_name="open_email_thread", arguments={}), None

        # Destructive file operations
        del_match = re.search(r"\bdelete\s+(?:the\s+)?(?:folder|file|directory)?\s*(.+)", lower)
        if del_match:
            path_arg = del_match.group(1).strip(" .?!'\"")
            if not path_arg or path_arg in ["this folder", "this"]:
                path_arg = str(settings.DATA_DIR / "scratch")
            return PlannedToolCall(tool_name="delete_file_or_folder", arguments={"path": path_arg}), None

        # Conversational fallback
        if lower in ["hello", "hi", "hey", "good morning", "good evening", "are you there"]:
            return None, "Yes, boss? How can I help you?"

        return None, "I'm ready, boss. You can ask me to open apps, play music, set reminders, manage tasks, or check your schedule."


intent_router = IntentRouter()
