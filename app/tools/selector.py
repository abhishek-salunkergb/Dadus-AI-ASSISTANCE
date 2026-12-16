"""Dynamic domain- and permission-aware tool selection for DADUS LLM and MCP callers."""
import re
from typing import Any, Dict, Iterable, List, Optional, Sequence, Set, Tuple

from app.tools.base import BaseTool

# Canonical domain mapping for all 61 registered tools.
# Tools may belong to multiple domains when naturally co-used.
TOOL_DOMAINS: Dict[str, Tuple[str, ...]] = {
    # Apps, Media & Volume
    "open_app": ("apps_media", "files_projects"),
    "close_app": ("apps_media",),
    "list_installed_apps": ("apps_media",),
    "discover_capabilities": ("apps_media", "system", "contacts"),
    "search_app_entities": ("apps_media", "contacts"),
    "inspect_app": ("apps_media", "system"),
    "app_interact": ("apps_media", "files_projects"),
    "play_music": ("apps_media",),
    "pause_music": ("apps_media",),
    "resume_music": ("apps_media",),
    "skip_music_track": ("apps_media",),
    "adjust_volume": ("apps_media",),
    "set_volume": ("apps_media",),
    "mute_volume": ("apps_media",),

    # Browser & Web
    "open_browser": ("browser", "gmail"),
    "search_web": ("browser",),
    "search_youtube": ("browser", "apps_media"),
    "open_project_github": ("browser", "files_projects"),
    "read_webpage": ("browser",),
    "fetch_web_search": ("browser",),

    # Gmail
    "open_gmail": ("gmail", "browser"),
    "find_recruiter_emails": ("gmail",),
    "open_email_thread": ("gmail", "browser"),
    "read_latest_email": ("gmail",),
    "search_emails": ("gmail",),
    "draft_email": ("gmail", "contacts"),
    "send_email": ("gmail", "contacts"),

    # Contacts & Communication
    "find_contact": ("contacts", "gmail"),
    "call_contact": ("contacts",),
    "message_contact": ("contacts",),
    "list_contacts": ("contacts",),
    "add_contact": ("contacts",),
    "delete_contact": ("contacts",),
    "import_contacts": ("contacts",),

    # Tasks & Daily Briefing
    "create_task": ("tasks", "schedule"),
    "list_tasks": ("tasks", "schedule"),
    "complete_task": ("tasks",),
    "delete_task": ("tasks",),
    "get_daily_briefing": ("tasks", "schedule", "reminders_alarms", "gmail"),

    # Reminders & Alarms
    "create_reminder": ("reminders_alarms", "schedule"),
    "modify_reminder": ("reminders_alarms",),
    "delete_reminder": ("reminders_alarms",),
    "list_reminders": ("reminders_alarms",),
    "set_alarm": ("reminders_alarms",),
    "list_alarms": ("reminders_alarms",),
    "cancel_alarm": ("reminders_alarms",),
    "modify_alarm": ("reminders_alarms",),

    # Calendar / Schedule
    "get_today_schedule": ("schedule", "tasks", "reminders_alarms"),
    "create_schedule_item": ("schedule", "reminders_alarms"),

    # Files & Projects
    "search_files": ("files_projects",),
    "read_document": ("files_projects",),
    "create_document": ("files_projects",),
    "delete_file_or_folder": ("files_projects",),
    "open_folder": ("files_projects",),
    "find_project_and_open": ("files_projects",),

    # System & Workstation
    "get_current_time": ("system", "schedule"),
    "get_system_status": ("system",),
    "take_screenshot": ("system", "files_projects"),
    "lock_device": ("system",),
    "toggle_bluetooth": ("system",),
    "clean_logs": ("system", "files_projects"),
    "save_workstation_state": ("system", "files_projects"),
    "restore_workstation_state": ("system", "files_projects"),

    # Camera & Gallery
    "open_camera": ("camera_gallery",),
    "record_video": ("camera_gallery",),
    "open_gallery": ("camera_gallery", "files_projects"),
    "show_recent_photos": ("camera_gallery", "files_projects"),

    # Memory
    "store_memory": ("memory",),
    "forget_memory": ("memory",),
}

BASELINE_CORE_TOOLS: Tuple[str, ...] = (
    "get_current_time",
    "get_system_status",
    "list_tasks",
    "create_task",
    "list_reminders",
    "search_web",
    "store_memory",
)

DOMAIN_KEYWORDS: Dict[str, Tuple[str, ...]] = {
    "apps_media": (
        "app", "application", "applications", "open app", "launch app", "close app",
        "installed app", "quit", "music", "song", "track", "spotify", "play", "pause",
        "resume music", "resume song", "resume playback", "resume playing",
        "resume spotify", "resume audio", "skip", "next", "volume", "mute",
        "unmute", "louder", "quieter", "audio", "sound", "media", "video",
        "capabilities", "discover", "inspect", "interact", "type", "write", "click",
        "notepad", "teams", "telegram", "window",
    ),
    "browser": (
        "browser", "chrome", "edge", "firefox", "website", "webpage", "page", "url",
        "http", "https", "link", "links", "dom", "scrape", "extract", "official",
        "career", "careers", "search", "google", "lookup", "research", "youtube",
        "watch", "github", "repo",
    ),
    "gmail": (
        "email", "emails", "mail", "gmail", "inbox", "thread", "sender", "subject",
        "reply", "respond", "draft", "compose", "recruiter", "interview", "job",
        "send", "unread", "newsletter",
    ),
    "contacts": (
        "contact", "contacts", "phone", "call", "dial", "ring", "message", "sms",
        "text", "whatsapp", "telegram", "teams", "number", "address book", "vcf",
        "import", "someone", "chat",
    ),
    "tasks": (
        "task", "tasks", "todo", "to-do", "complete", "done", "finish", "briefing",
        "morning", "summary", "priorities", "backlog", "checklist",
    ),
    "reminders_alarms": (
        "remind", "reminder", "reminders", "alarm", "alarms", "wake", "timer",
        "snooze", "alert", "notify", "tonight", "tomorrow", "morning",
    ),
    "schedule": (
        "schedule", "calendar", "event", "meeting", "appointment", "agenda",
        "today", "plan my day", "briefing", "busy", "free slot",
    ),
    "files_projects": (
        "file", "files", "folder", "directory", "path", "pdf", "docx", "doc", "txt",
        "markdown", "report", "summary", "summarize", "synopsis", "save", "write",
        "create", "download", "downloads", "document", "documents", "delete", "remove",
        "clean", "project", "code", "vscode", "vs code", "cursor", "editor", "github",
        "repo", "workstation", "organize",
    ),
    "system": (
        "system", "status", "cpu", "ram", "memory usage", "battery", "disk", "time",
        "date", "screenshot", "capture", "screen", "lock", "bluetooth",
        "workstation", "wrap up", "snapshot", "restore",
    ),
    "camera_gallery": (
        "camera", "photo", "photos", "picture", "pictures", "gallery", "selfie",
        "record", "video", "image", "images", "recent shots",
    ),
    "memory": (
        "remember", "forget", "prefer", "preference", "favorite", "favourite",
        "my name", "memory", "memories", "fact", "save that", "note that",
    ),
}

DOMAIN_COOCCURRENCE: Dict[str, Tuple[str, ...]] = {
    "gmail": ("contacts", "tasks", "reminders_alarms"),
    "files_projects": ("system", "apps_media"),
    "schedule": ("reminders_alarms", "tasks"),
    "reminders_alarms": ("schedule",),
    "camera_gallery": ("files_projects",),
}

BROAD_COMPLEX_DOMAINS: Tuple[str, ...] = (
    "tasks",
    "reminders_alarms",
    "schedule",
    "gmail",
    "contacts",
    "browser",
    "apps_media",
    "memory",
)


def is_tool_runtime_eligible(
    tool_name: str,
    *,
    device_id: Optional[str] = None,
    respect_runtime_state: bool = True,
) -> bool:
    """Return True if tool_name passes device RBAC, lock screen, and user capability toggles."""
    from app.devices.device_manager import device_manager
    from app.security.permissions import permission_manager

    if not device_manager.can_device_execute_tool(device_id, tool_name):
        return False

    if respect_runtime_state:
        from app.security.lock_screen import check_lock_screen_restriction
        if check_lock_screen_restriction(tool_name):
            return False

    cap_ok, _ = permission_manager.check_tool_capability(tool_name)
    if not cap_ok:
        return False

    return True


def select_tools(
    all_tools: Sequence[BaseTool],
    *,
    query: Optional[str] = None,
    session_context: Optional[Dict[str, Any]] = None,
    device_id: Optional[str] = None,
    domain: Optional[str] = None,
    recent_tool_names: Optional[Iterable[str]] = None,
    complexity: str = "standard",
    max_tools: int = 24,
    respect_runtime_state: bool = True,
) -> List[BaseTool]:
    """
    Select eligible, domain-relevant tools for LLM/MCP usage.
    Never exposes unauthorized tools; avoids bloating every turn with all 61 schemas
    while keeping custom/test tools and genuinely relevant multi-domain tools accessible.
    """
    eligible = [
        t for t in all_tools
        if is_tool_runtime_eligible(
            t.name, device_id=device_id, respect_runtime_state=respect_runtime_state
        )
    ]
    if not eligible:
        return []

    clean_domain = (domain or "").strip().lower()
    clean_query = (query or "").strip()

    # No query, domain, or context hint -> return full caller-eligible set (standard MCP startup behavior)
    if not clean_query and not clean_domain and not session_context:
        return eligible

    if clean_domain in ("all", "*"):
        return eligible

    matched_domains: Set[str] = set()
    domain_strength: Dict[str, int] = {}
    if clean_domain:
        for d in re.split(r"[,;\s]+", clean_domain):
            if d in DOMAIN_KEYWORDS:
                matched_domains.add(d)
                domain_strength[d] = domain_strength.get(d, 0) + 3

    q_lower = clean_query.lower()
    q_tokens = set(re.findall(r"[a-z0-9_]{2,}", q_lower))
    for dom, kw_tuple in DOMAIN_KEYWORDS.items():
        hits = 0
        for kw in kw_tuple:
            if " " in kw:
                if kw in q_lower:
                    hits += 1
            elif kw in q_tokens:
                hits += 1
        if hits > 0:
            matched_domains.add(dom)
            domain_strength[dom] = domain_strength.get(dom, 0) + hits

    # Session context domain signals (e.g. an open email draft implies gmail + contacts)
    if isinstance(session_context, dict):
        if session_context.get("active_email") or session_context.get("active_email_draft"):
            matched_domains.update(("gmail", "contacts", "tasks"))
        if session_context.get("active_app") or session_context.get("active_song"):
            matched_domains.add("apps_media")
        if session_context.get("active_messaging_app") or session_context.get("active_contact"):
            matched_domains.add("contacts")
        if session_context.get("active_file") or session_context.get("active_project"):
            matched_domains.add("files_projects")
        if session_context.get("active_search_results") or session_context.get("active_search_query"):
            matched_domains.update(("browser", "apps_media"))
        if session_context.get("active_reminder_title"):
            matched_domains.add("reminders_alarms")

    # Apply light ordered co-occurrence weights for matched domains
    cooccur_weights: Dict[str, int] = {}
    for dom in matched_domains:
        for rank, sibling in enumerate(DOMAIN_COOCCURRENCE.get(dom, ())):
            weight = max(14, 24 - rank * 4)
            cooccur_weights[sibling] = max(cooccur_weights.get(sibling, 0), weight)

    expanded_domains = set(matched_domains) | set(cooccur_weights.keys())

    # Open-ended / ambiguous queries with zero domain hits get a safe cross-domain subset
    if not expanded_domains:
        expanded_domains.update(BROAD_COMPLEX_DOMAINS)
    elif complexity == "complex" and len(q_tokens) >= 10:
        expanded_domains.update(("tasks", "reminders_alarms", "memory"))

    recent_set: Set[str] = {str(n) for n in (recent_tool_names or []) if n}
    baseline_set: Set[str] = set(BASELINE_CORE_TOOLS)

    scored: List[Tuple[int, int, BaseTool]] = []
    for idx, tool in enumerate(eligible):
        t_name = tool.name
        t_domains = TOOL_DOMAINS.get(t_name)

        # Custom / dynamically registered tools (e.g. tests/plugins) are never pruned out
        if t_domains is None:
            scored.append((100, -idx, tool))
            continue

        direct_dom_hits = len(set(t_domains) & matched_domains)
        dom_kw_bonus = max((min(4, domain_strength.get(d, 0)) * 10 for d in t_domains), default=0)
        expanded_dom_hits = len(set(t_domains) & expanded_domains)
        sibling_bonus = max((cooccur_weights.get(d, 0) for d in t_domains), default=0)
        name_token_hits = sum(1 for tok in t_name.lower().split("_") if tok in q_tokens and len(tok) > 2)
        desc_tokens = set(re.findall(r"[a-z0-9_]{3,}", (tool.description or "").lower()))
        desc_hits = len(desc_tokens & q_tokens)

        score = 0
        if t_name in recent_set:
            score += 90
        if direct_dom_hits > 0:
            score += 60 + dom_kw_bonus + direct_dom_hits * 8
        elif sibling_bonus > 0:
            score += sibling_bonus
        elif expanded_dom_hits > 0:
            score += 18 + expanded_dom_hits * 4
        if name_token_hits > 0:
            score += 35 + name_token_hits * 8
        if desc_hits >= 2:
            score += min(20, desc_hits * 5)
        if t_name in baseline_set:
            score += 8

        if score > 0:
            scored.append((score, -idx, tool))

    scored.sort(key=lambda item: (item[0], item[1]), reverse=True)
    cap = max(len(recent_set) + 4, int(max_tools or 24))
    selected = [item[2] for item in scored[:cap]]

    # Preserve canonical registration order for deterministic schemas
    selected_names = {t.name for t in selected}
    return [t for t in eligible if t.name in selected_names]
